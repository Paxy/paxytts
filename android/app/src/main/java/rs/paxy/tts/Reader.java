package rs.paxy.tts;

import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioTrack;
import android.media.PlaybackParams;
import android.content.Context;
import android.os.Handler;
import android.os.PowerManager;
import android.os.Looper;
import android.util.Log;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Čita tekst rečenicu po rečenici uz punu kontrolu (pauza, skip, skok na rečenicu, napredak).
 * Audio se kešira po TAČNOM indeksu rečenice i svi UI pozivi nose generaciju posla, tako da posle
 * skoka nema ni pogrešne rečenice ni skakanja liste.
 */
public class Reader {

    private static final String TAG = "PaxyReader";
    public static final int STATE_IDLE = 0, STATE_PLAYING = 1, STATE_PAUSED = 2, STATE_BUFFERING = 3;

    public interface Listener {
        void onSentences(List<String> sentences);

        void onSentenceStart(int index);

        void onProgress(int index, float fraction);

        void onState(int state);

        void onError(String message);

        void onDone();
    }

    private final Handler ui = new Handler(Looper.getMainLooper());
    private final List<String> sentences = new ArrayList<>();
    private final java.util.LinkedHashMap<Integer, byte[]> audio =
            new java.util.LinkedHashMap<Integer, byte[]>(80, 0.75f, true) {
                @Override
                protected boolean removeEldestEntry(java.util.Map.Entry<Integer, byte[]> e) {
                    return size() > 80;                 // do ~80 rečenica unapred nazad u kešu
                }
            };
    private final Set<Integer> inflight = ConcurrentHashMap.newKeySet();
    /** Vraća keširani audio ali ga NE briše — slušanje istog dela ponovo ne ide na server. */
    private synchronized byte[] cacheGet(int k) {
        return audio.get(k);
    }

    private synchronized void cachePut(int k, byte[] b) {
        audio.put(k, b);
    }

    private synchronized boolean cacheHas(int k) {
        return audio.containsKey(k);
    }

    private void cacheReset() {
        synchronized (this) {
            audio.clear();
        }
    }

    private volatile HttpURLConnection conn;            // tekući zahtev, da ga možemo prekinuti
    private final Handler timer = new Handler(Looper.getMainLooper());
    private Runnable pendingSeek;
    private volatile boolean paused;
    private volatile int index;
    private volatile int gen;              // generacija posla: stariji poslovi se odbacuju
    private volatile boolean prefetching;
    private static final int LOOKAHEAD = 4;   // koliko rečenica unapred držimo u kešu
    private volatile AudioTrack track;
    private volatile Thread worker;
    private Context ctx;
    private PowerManager.WakeLock wakeLock;
    private volatile float speed = 1.0f;
    private String base = TtsClient.DEFAULT_BASE;
    private String voice = "dragana";
    private final java.util.List<Listener> listeners = new java.util.concurrent.CopyOnWriteArrayList<>();

    public List<String> getSentences() {
        return sentences;
    }

    public int getIndex() {
        return index;
    }

    public int getTotal() {
        return sentences.size();
    }

    public boolean isPlaying() {
        Thread w = worker;
        return w != null && w.isAlive() && !paused;
    }

    /** Brzina čitanja (0,5–2,0); visina glasa ostaje ista jer Android presample-uje ovako. */
    public void setSpeed(float s) {
        speed = Math.max(0.5f, Math.min(2.0f, s));
        AudioTrack t = track;
        if (t != null) {
            try {
                t.setPlaybackParams(new PlaybackParams().setSpeed(speed).setPitch(1.0f));
            } catch (Exception e) {
                Log.w(TAG, "setSpeed: " + e.getMessage());
            }
        }
    }

    public float getSpeed() {
        return speed;
    }

    public void setVoice(String voice) {
        this.voice = voice;
    }

    public void setBase(String base) {
        this.base = base;
    }

    /** Potrebno za wake lock (drži CPU budnim dok traje reprodukcija). */
    public void attach(Context c) {
        ctx = c.getApplicationContext();
    }

    private void acquireWake() {
        if (wakeLock == null && ctx != null) {
            PowerManager pm = (PowerManager) ctx.getSystemService(Context.POWER_SERVICE);
            if (pm != null) {
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PaxyTTS:play");
                wakeLock.setReferenceCounted(false);
            }
        }
        if (wakeLock != null && !wakeLock.isHeld()) {
            wakeLock.acquire(30 * 60 * 1000L);
        }
    }

    private void releaseWake() {
        if (wakeLock != null && wakeLock.isHeld()) {
            wakeLock.release();
        }
    }

    public void setListener(Listener l) {
        listeners.clear();
        if (l != null) {
            listeners.add(l);
        }
    }

    public void addListener(Listener l) {
        if (l != null && !listeners.contains(l)) {
            listeners.add(l);
        }
    }

    public void removeListener(Listener l) {
        listeners.remove(l);
    }

    /** Učitava stranu i priprema rečenice. */
    public void loadUrl(final String url) {
        final int myGen = ++gen;
        stopTrack();
        cacheReset();
        postState(STATE_BUFFERING, myGen);
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    String text = fetchPageText(url);
                    if (myGen != gen) {
                        return;
                    }
                    if (text == null || text.trim().isEmpty()) {
                        postError("Nisam našao tekst na strani.", myGen);
                        return;
                    }
                    setText(text);
                } catch (Exception e) {
                    postError("Greška: " + e.getMessage(), myGen);
                }
            }
        }, "reader-url").start();
    }

    /** Postavlja tekst i priprema listu rečenica (ne pušta sam). Uvek počinje od prve rečenice. */
    public void setText(String text) {
        final int myGen = ++gen;      // prekini sve što je radilo na prethodnom tekstu
        cancelInflight();
        stopTrack();
        paused = false;
        index = 0;                    // novi sadržaj uvek kreće od početka
        sentences.clear();
        sentences.addAll(TtsClient.splitSentences(text));
        cacheReset();
        final List<String> copy = new ArrayList<>(sentences);
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (myGen != gen) {
                    return;
                }
                for (Listener l : listeners) {
                    l.onSentences(copy);
                    l.onSentenceStart(0);
                }
            }
        });
    }

    public void play() {
        if (paused && track != null) {
            paused = false;
            try {
                track.play();
            } catch (IllegalStateException ignored) {
            }
            postState(STATE_PLAYING, gen);
            return;
        }
        startAt(index);
    }

    public void playFrom(int i) {
        if (sentences.isEmpty()) {
            return;
        }
        final int target = Math.max(0, Math.min(i, sentences.size() - 1));
        // debounce: brzo povlačenje slajdera ne sme da pošalje deset zahteva
        if (pendingSeek != null) {
            timer.removeCallbacks(pendingSeek);
        }
        cancelInflight();
        pendingSeek = new Runnable() {
            @Override
            public void run() {
                pendingSeek = null;
                startAt(target);
            }
        };
        timer.postDelayed(pendingSeek, 180);
    }

    public void pause() {
        paused = true;
        AudioTrack t = track;
        if (t != null) {
            try {
                t.pause();
            } catch (IllegalStateException ignored) {
            }
        }
        postState(STATE_PAUSED, gen);
    }

    public void stop() {
        final int myGen = ++gen;
        paused = false;
        cancelInflight();
        stopTrack();
        releaseWake();
        worker = null;
        postState(STATE_IDLE, myGen);
    }

    public void next() {
        if (sentences.isEmpty()) {
            return;
        }
        playFrom(Math.min(index + 1, sentences.size() - 1));
    }

    public void prev() {
        playFrom(Math.max(0, index - 1));
    }

    private void startAt(final int target) {
        if (sentences.isEmpty()) {
            return;
        }
        final int start = Math.max(0, Math.min(target, sentences.size() - 1));
        final int myGen = ++gen;       // 1) svi stariji poslovi postaju nevažeći
        cancelInflight();              // 2) prekini HTTP zahtev koji još visi na serveru
        stopTrack();                   // 3) zvuk koji ide se prekida
        paused = false;
        index = start;                 // 4) next/prev računaju od tačnog indeksa
        // keš ostaje: vraćanje na već pročitan deo je trenutno i ne dira GPU
        postState(STATE_BUFFERING, myGen);

        worker = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    for (int k = start; k < sentences.size(); k++) {
                        if (myGen != gen) {
                            return;
                        }
                        index = k;
                        postSentenceStart(k, myGen);
                        byte[] pcm = cacheGet(k);
                        if (pcm == null) {
                            ensurePrefetcher(myGen);
                            pcm = awaitCached(k, myGen, sentences.get(k));
                        }

                        if (myGen != gen) {
                            return;
                        }
                        if (pcm == null || pcm.length == 0) {
                            continue;
                        }
                        ensurePrefetcher(myGen);   // jedna nit puni keš do LOOKAHEAD unapred
                        postState(STATE_PLAYING, myGen);
                        acquireWake();
                        playPcm(pcm, k, myGen);
                    }
                    if (myGen == gen) {
                        ui.post(new Runnable() {
                            @Override
                            public void run() {
                                if (myGen == gen) {
                                    for (Listener l : listeners) {
                                        l.onDone();
                                    }
                                }
                            }
                        });
                    }
                } catch (Exception e) {
                    Log.e(TAG, "worker: " + e.getMessage());
                    postError("Greška: " + e.getMessage(), myGen);
                } finally {
                    if (myGen == gen) {
                        stopTrack();
                        releaseWake();
                    }
                    if (worker == Thread.currentThread()) {
                        worker = null;
                    }
                }
            }
        }, "reader-play");
        worker.start();
    }

    // ---------- HTTP ----------

    private String fetchPageText(String url) throws IOException {
        String endpoint = TtsClient.withToken(
                base.replaceAll("/+$", "") + "/page?url=" + URLEncoder.encode(url, "UTF-8"));
        HttpURLConnection c = (HttpURLConnection) new URL(endpoint).openConnection();
        c.setConnectTimeout(8000);
        c.setReadTimeout(30000);
        try {
            int code = c.getResponseCode();
            String body = new String(readBytes(code == 200 ? c.getInputStream() : c.getErrorStream()), "UTF-8");
            if (code != 200) {
                throw new IOException("HTTP " + code);
            }
            return new org.json.JSONObject(body).optString("text", "");
        } catch (org.json.JSONException e) {
            throw new IOException("loš JSON");
        } finally {
            c.disconnect();
        }
    }

    private byte[] fetch(String sentence) {
        String url = TtsClient.buildUrl(base, sentence, voice, "pcm16");
        int[] backoff = {0, 200, 400, 700, 1100, 1600, 2200, 3000, 4000};
        for (int attempt = 0; attempt < backoff.length; attempt++) {
            if (attempt > 0) {
                try {
                    Thread.sleep(backoff[attempt]);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return null;
                }
            }
            HttpURLConnection c = null;
            try {
                c = (HttpURLConnection) new URL(url).openConnection();
                c.setConnectTimeout(8000);
                c.setReadTimeout(90000);
                conn = c;
                int code = c.getResponseCode();
                if (code == 503 || code == 429) {
                    Log.w(TAG, "server busy, pokušaj " + (attempt + 1));
                    continue;                        // server je odbio da ne bi gušio red
                }
                if (code != 200) {
                    continue;
                }
                byte[] b = readBytes(c.getInputStream());
                return b.length > 0 ? b : null;
            } catch (IOException e) {
                Log.w(TAG, "fetch: " + e.getMessage());
            } finally {
                if (c != null) {
                    c.disconnect();
                }
                if (conn == c) {
                    conn = null;
                }
            }
        }
        return null;
    }

    /** Prekida HTTP zahtev koji visi — server tada ne mora da završi sintezu. */
    private void cancelInflight() {
        HttpURLConnection c = conn;
        if (c != null) {
            try {
                c.disconnect();
            } catch (Exception ignored) {
            }
        }
    }

    /**
     * Jedna pozadinska nit puni keš rečenicama ispred trenutne (do LOOKAHEAD).
     * Jedan zahtev u letu — server ima ograničen red, pa ne zatrpavamo GPU.
     */
    private void ensurePrefetcher(final int myGen) {
        if (prefetching) {
            return;
        }
        prefetching = true;
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    while (myGen == gen) {
                        int cur = index;
                        int target = -1;
                        for (int i = cur; i <= Math.min(cur + LOOKAHEAD, sentences.size() - 1); i++) {
                            if (!cacheHas(i) && !inflight.contains(i)) {
                                target = i;
                                break;
                            }
                        }
                        if (target < 0) {
                            Thread.sleep(90);
                            continue;
                        }
                        if (!inflight.add(target)) {
                            Thread.sleep(60);
                            continue;
                        }
                        try {
                            byte[] b = fetch(sentences.get(target));
                            if (b != null && myGen == gen) {
                                cachePut(target, b);
                            }
                        } finally {
                            inflight.remove(target);
                        }
                    }
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                } finally {
                    prefetching = false;
                }
            }
        }, "reader-prefetch").start();
    }

    /** Sačekaj da prefetch ubaci rečenicu u keš; ako niko ne radi na njoj, uradi sam. */
    private byte[] awaitCached(int k, int myGen, String sentence) {
        long deadline = System.currentTimeMillis() + 45000;
        while (System.currentTimeMillis() < deadline && myGen == gen) {
            byte[] b = cacheGet(k);
            if (b != null) {
                return b;
            }
            if (!prefetching && !inflight.contains(k)) {
                break;                      // niko je ne sprema — preuzimam ja
            }
            try {
                Thread.sleep(40);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                break;
            }
        }
        byte[] b = cacheGet(k);
        if (b != null) {
            return b;
        }
        if (inflight.add(k)) {               // samo jedan zahtev u letu za istu rečenicu
            try {
                return fetch(sentence);
            } finally {
                inflight.remove(k);
            }
        }
        return null;
    }

    /** Sinteza jednog komada (koristi je prefetch nit). */
    private void startPrefetch(final int k, final int myGen) {
        if (k >= sentences.size() || myGen != gen) {
            return;
        }
        if (cacheHas(k) || !inflight.add(k)) {
            return;
        }
        final String s = sentences.get(k);
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    if (myGen != gen) {
                        return;
                    }
                    byte[] b = fetch(s);
                    if (b != null && myGen == gen) {
                        cachePut(k, b);
                    }
                } finally {
                    inflight.remove(k);
                }
            }
        }, "reader-prefetch").start();
    }

    // ---------- audio ----------

    private AudioTrack newTrack(int size) {
        AudioTrack t = new AudioTrack.Builder()
                .setAudioAttributes(new AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build())
                .setAudioFormat(new AudioFormat.Builder()
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setSampleRate(TtsClient.SAMPLE_RATE)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                        .build())
                .setTransferMode(AudioTrack.MODE_STREAM)
                .setBufferSizeInBytes(size)
                .build();
        t.play();
        try {
            t.setPlaybackParams(new PlaybackParams().setSpeed(speed).setPitch(1.0f));
        } catch (Exception e) {
            Log.w(TAG, "brzina nije primenjena: " + e.getMessage());
        }
        return t;
    }

    private void playPcm(byte[] pcm, int sentenceIndex, int myGen) throws InterruptedException {
        if (myGen != gen) {
            return;
        }
        int min = AudioTrack.getMinBufferSize(TtsClient.SAMPLE_RATE,
                AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT);
        int size = Math.max(min, 32768);
        AudioTrack t = newTrack(size);
        track = t;
        int off = 0;
        int restarts = 0;
        long headAtStart = System.currentTimeMillis();
        try {
            while (off < pcm.length) {
                if (myGen != gen) {
                    break;
                }
                if (paused) {
                    Thread.sleep(60);
                    continue;
                }
                int n = Math.min(size, pcm.length - off);
                int wrote = t.write(pcm, off, n);
                if (wrote <= 0) {
                    break;
                }
                off += wrote;
            }
            long frames = pcm.length / 2L;
            while (myGen == gen && t.getPlaybackHeadPosition() < frames) {
                if (paused) {
                    Thread.sleep(60);
                    continue;
                }
                // watchdog: ako se glava ne pomeri 3 s, kanal je zaglavio — napravi nov i nastavi
                if (t.getPlaybackHeadPosition() == 0
                        && System.currentTimeMillis() - headAtStart > 3000 && restarts < 2) {
                    restarts++;
                    Log.w(TAG, "kanal stoji, restart " + restarts);
                    try {
                        t.stop();
                        t.release();
                    } catch (Exception ignored) {
                    }
                    t = newTrack(size);
                    track = t;
                    t.write(pcm, 0, pcm.length);
                    headAtStart = System.currentTimeMillis();
                    continue;
                }
                float done = (float) t.getPlaybackHeadPosition() / Math.max(1, frames);
                postProgress(sentenceIndex, done, myGen);
                Thread.sleep(120);
            }
            if (myGen == gen) {
                postProgress(sentenceIndex, 1f, myGen);
            }
        } catch (IllegalStateException e) {
            Log.w(TAG, "track prekinut: " + e.getMessage());
        }
        try {
            t.stop();
        } catch (IllegalStateException ignored) {
        }
        t.release();
        if (track == t) {
            track = null;
        }
    }

    private void stopTrack() {
        AudioTrack t = track;
        track = null;
        if (t != null) {
            try {
                t.pause();
                t.flush();
                t.stop();
            } catch (IllegalStateException ignored) {
            }
            t.release();
        }
    }

    // ---------- UI mostovi (svi proveravaju generaciju) ----------

    private void postSentenceStart(final int i, final int myGen) {
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (myGen == gen) {
                    for (Listener l : listeners) {
                        l.onSentenceStart(i);
                    }
                }
            }
        });
    }

    private void postProgress(final int sentenceIndex, final float inSentence, final int myGen) {
        final int total = Math.max(1, sentences.size());
        final float overall = (sentenceIndex + Math.min(1f, inSentence)) / total;
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (myGen == gen) {
                    for (Listener l : listeners) {
                        l.onProgress(sentenceIndex, overall);
                    }
                }
            }
        });
    }

    private void postState(final int s, final int myGen) {
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (myGen == gen) {
                    for (Listener l : listeners) {
                        l.onState(s);
                    }
                }
            }
        });
    }

    private void postError(final String m, final int myGen) {
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (myGen == gen) {
                    for (Listener l : listeners) {
                        l.onError(m);
                    }
                }
            }
        });
    }

    private static byte[] readBytes(InputStream in) throws IOException {
        if (in == null) {
            return new byte[0];
        }
        ByteArrayOutputStream bo = new ByteArrayOutputStream();
        byte[] b = new byte[8192];
        int n;
        while ((n = in.read(b)) > 0) {
            bo.write(b, 0, n);
        }
        in.close();
        return bo.toByteArray();
    }
}
