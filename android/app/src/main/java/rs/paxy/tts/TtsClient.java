package rs.paxy.tts;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.UnsupportedEncodingException;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.List;

/**
 * Pure-Java klijent prema PaxyTTS serveru. Namerno bez android.* importa da bi
 * se URL/splitter/stream logika testirala na JVM-u (testDebugUnitTest).
 */
public final class TtsClient {

    public static final int SAMPLE_RATE = 24000;
    /**
     * Najduži komad koji ide serveru u jednom zahtevu. Preko ovoga se rečenica seče i
     * dobija tačku (model na odsečenom tekstu izmišlja rep), pa je granica namerno
     * visoka: na 320 se veštačka tačka javlja samo kod ekstremno dugačkih rečenica.
     */
    public static final int MAX_CHUNK = 320;
    public static final String DEFAULT_BASE = "http://192.168.1.10:8790";

    /** Podrazumevani API token (menja se u Podešavanjima). Gateway odbija zahteve bez njega. */
    public static final String DEFAULT_TOKEN = "CHANGE_ME";
    public static volatile String API_TOKEN = DEFAULT_TOKEN;

    /** Dodaje token na već formiran URL. */
    public static String withToken(String url) {
        String tk = API_TOKEN == null ? "" : API_TOKEN.trim();
        if (tk.isEmpty()) {
            return url;
        }
        return url + (url.contains("?") ? "&" : "?") + "token=" + encode(tk);
    }

    private TtsClient() {
    }

    /** Gradi /tts URL sa URL-encoded tekstom. */
    public static String buildUrl(String base, String text, String voice, String fmt) {
        String b = (base == null || base.trim().isEmpty()) ? DEFAULT_BASE : base.trim();
        while (b.endsWith("/")) {
            b = b.substring(0, b.length() - 1);
        }
        StringBuilder sb = new StringBuilder(b).append("/tts?fmt=").append(fmt == null ? "pcm16" : fmt);
        sb.append("&text=").append(encode(text == null ? "" : text));
        if (voice != null && !voice.trim().isEmpty()) {
            sb.append("&voice=").append(encode(voice.trim()));
        }
        return withToken(sb.toString());
    }

    public static String healthUrl(String base) {
        String b = (base == null || base.trim().isEmpty()) ? DEFAULT_BASE : base.trim();
        return (b.endsWith("/") ? b.substring(0, b.length() - 1) : b) + "/health";
    }

    static String encode(String s) {
        try {
            return URLEncoder.encode(s, "UTF-8");
        } catch (UnsupportedEncodingException e) {
            throw new IllegalStateException(e);
        }
    }

    /**
     * deli tekst na rečenice (max len po komadu) — server sintetiše po komadu,
     * pa prvi zvuk stiže mnogo ranije nego da ide ceo pasus odjednom.
     */
    public static List<String> splitSentences(String text) {
        List<String> out = new ArrayList<>();
        if (text == null) {
            return out;
        }
        String norm = text.replace('\n', ' ').replace('\r', ' ').replaceAll("\\s+", " ").trim();
        if (norm.isEmpty()) {
            return out;
        }
        StringBuilder cur = new StringBuilder();
        for (int i = 0; i < norm.length(); i++) {
            char c = norm.charAt(i);
            cur.append(c);
            boolean terminator = (c == '.' || c == '!' || c == '?');
            if (terminator) {
                char next = (i + 1 < norm.length()) ? norm.charAt(i + 1) : ' ';
                boolean decimal = c == '.' && i > 0 && i + 1 < norm.length()
                        && Character.isDigit(norm.charAt(i - 1)) && Character.isDigit(next);
                boolean endsText = (i + 1 >= norm.length());
                // "2025. godine", "10. decembra": tačka posle broja, a rečenica teče dalje —
                // ako se ovde preseče, server dobije "2025." i "godine" kao dve rečenice (dve pauze)
                boolean dateDot = c == '.' && i > 0 && Character.isDigit(norm.charAt(i - 1))
                        && numberDotContinuesDate(norm, i);
                // "npr.", "str.", "dr." — tačka pripada skraćenici, ne rečenici
                boolean abbrevDot = c == '.' && dotEndsAbbreviation(norm, i);
                // "Prva rečenica. druga nastavlja…" — posle tačke MALO slovo: rečenica teče dalje.
                // Tačka je kraj samo kad sledi veliko slovo (ili je kraj teksta).
                boolean continuesLower = sentenceContinuesLower(norm, i);
                if (!decimal && !dateDot && !abbrevDot && !continuesLower
                        && (endsText || Character.isWhitespace(next)) && cur.length() >= 12) {
                    out.add(cur.toString().trim());
                    cur.setLength(0);
                }
            } else if (cur.length() >= MAX_CHUNK) {
                // predugačko bez tačke: seci na zarezu (prirodna pauza) i ZATVORI rečenicu,
                // jer model na odsečenom tekstu ume da izmisli rep
                String buf = cur.toString();
                int cut = Math.max(buf.lastIndexOf(", "), Math.max(buf.lastIndexOf("; "), buf.lastIndexOf(": ")));
                if (cut > 80) {
                    out.add(buf.substring(0, cut + 1).trim());
                    String rest = buf.substring(cut + 1).trim();
                    cur.setLength(0);
                    cur.append(rest);
                } else {
                    int sp = buf.lastIndexOf(' ');
                    if (sp > 80) {
                        out.add(buf.substring(0, sp).trim() + ".");
                        String rest = buf.substring(sp + 1);
                        cur.setLength(0);
                        cur.append(rest);
                    }
                }
            }
        }
        if (cur.toString().trim().length() > 0) {
            String tail = cur.toString().trim();
            char lastCh = tail.charAt(tail.length() - 1);
            if (lastCh != '.' && lastCh != '!' && lastCh != '?') {
                tail = tail + ".";            // nikad ne šalji odsečenu rečenicu
            }
            out.add(tail);
        }
        // kratke rečenice se spajaju sa sledećom: svaka granica je potencijalna pauza
        List<String> joined = new ArrayList<>();
        for (String s0 : out) {
            String t0 = s0.trim();
            if (t0.isEmpty()) {
                continue;
            }
            if (!joined.isEmpty()) {
                int li = joined.size() - 1;
                String prev = joined.get(li);
                // spajamo samo zaista kratke isečke ("Da.", "Naravno.", "OK.")
                if (prev.length() < 25 && t0.length() < 25
                        && prev.length() + t0.length() + 1 <= MAX_CHUNK) {
                    joined.set(li, prev + " " + t0);
                    continue;
                }
            }
            joined.add(t0);
        }
        out = joined;

        // spoji samo prave ostatke (bez završne tačke) i samo ako ne prelazi granicu
        List<String> merged = new ArrayList<>();
        for (String s : out) {
            String t = s.trim();
            if (t.isEmpty()) {
                continue;
            }
            char lastChar = t.charAt(t.length() - 1);
            boolean realSentence = lastChar == '.' || lastChar == '!' || lastChar == '?';
            if (!realSentence && !merged.isEmpty() && t.length() < 15
                    && merged.get(merged.size() - 1).length() + t.length() + 1 <= MAX_CHUNK) {
                int last = merged.size() - 1;
                merged.set(last, merged.get(last) + " " + t);
            } else {
                merged.add(t);
            }
        }
        return merged;
    }

    /**
     * Tačka posle koje (posle razmaka) sledi MALO slovo nije kraj rečenice: tekst kao
     * „Prva rečenica. druga nastavlja…" teče dalje i mora ostati jedan zahtev — inače model
     * na isečenom komadu spusti intonaciju i napravi pauzu nasred rečenice.
     */
    static boolean sentenceContinuesLower(String s, int dotIndex) {
        int k = dotIndex + 1;
        while (k < s.length() && Character.isWhitespace(s.charAt(k))) {
            k++;
        }
        if (k >= s.length()) {
            return false;                       // kraj teksta je uvek kraj rečenice
        }
        return Character.isLowerCase(s.charAt(k));
    }

    /** Tačka posle skraćenice ("npr.", "str.", "dr.") nije kraj rečenice. */
    static boolean dotEndsAbbreviation(String s, int dotIndex) {
        int b = dotIndex - 1;
        while (b >= 0 && Character.isLetter(s.charAt(b))) {
            b--;
        }
        int start = b + 1;
        if (start == dotIndex || dotIndex - start > 5) {
            return false;
        }
        // jedno slovo + tačka je uvek skraćenica („g.", „v."), nikad kraj rečenice
        if (dotIndex - start == 1) {
            return true;
        }
        return ABBREV_WORDS.contains(s.substring(start, dotIndex).toLowerCase());
    }

    /** Skraćenice posle kojih tačka ne prekida rečenicu. */
    private static final java.util.Set<String> ABBREV_WORDS = new java.util.HashSet<>(java.util.Arrays.asList(
            "npr", "tj", "itd", "dr", "prof", "doc", "mr", "str", "br", "ul", "god", "sv", "tzv",
            "sl", "ost", "op", "cl", "čl", "st", "tbl", "upor", "g", "t.j", "o.g", "v.d"));

    /**
     * Da li tačka na {@code dotIndex} pripada datumu/godini koja se nastavlja ("2025. godine",
     * "10. decembra", "2025. donosi…") — tada NIJE kraj rečenice.
     */
    static boolean numberDotContinuesDate(String s, int dotIndex) {
        int k = dotIndex + 1;
        while (k < s.length() && Character.isWhitespace(s.charAt(k))) {
            k++;
        }
        if (k >= s.length()) {
            return false;
        }
        int e = k;
        while (e < s.length() && Character.isLetter(s.charAt(e))) {
            e++;
        }
        if (e == k) {
            return false;                       // posle tačke nije reč (npr. "5.!" ili "5. 6.")
        }
        String word = s.substring(k, e).toLowerCase();
        if (DATE_WORDS.contains(word)) {
            return true;
        }
        // godina (3-4 cifre) za kojom rečenica nastavlja malim slovom: "2025. donosi promene"
        int b = dotIndex - 1;
        int digits = 0;
        while (b >= 0 && Character.isDigit(s.charAt(b))) {
            digits++;
            b--;
        }
        return digits >= 3 && Character.isLowerCase(s.charAt(k));
    }

    /** Reči koje posle "N." znače datum/godinu, ne novu rečenicu. */
    private static final java.util.Set<String> DATE_WORDS = new java.util.HashSet<>(java.util.Arrays.asList(
            "godine", "godini", "godinu", "godina", "g",
            "januar", "januara", "januaru", "januarom",
            "februar", "februara", "februaru", "februarom",
            "mart", "marta", "martu", "martom",
            "april", "aprila", "aprilu", "aprilom",
            "maj", "maja", "maju", "majem",
            "jun", "juna", "junu", "junom",
            "jul", "jula", "julu", "julom",
            "avgust", "avgusta", "avgustu", "avgustom",
            "septembar", "septembra", "septembru", "septembrom",
            "oktobar", "oktobra", "oktobru", "oktobrom",
            "novembar", "novembra", "novembru", "novembrom",
            "decembar", "decembra", "decembru", "decembrom"));

    /** Kaže gateway-u da ne gasi GPU host (minutes=0 poništava). Ne blokira UI. */
    public static void hold(final String base, final int minutes) {
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    String b = (base == null || base.trim().isEmpty()) ? DEFAULT_BASE : base.trim();
                    b = b.endsWith("/") ? b.substring(0, b.length() - 1) : b;
                    HttpURLConnection c = (HttpURLConnection)
                            new URL(withToken(b + "/hold?minutes=" + minutes)).openConnection();
                    c.setConnectTimeout(4000);
                    c.setReadTimeout(4000);
                    c.getResponseCode();
                    c.disconnect();
                } catch (Exception ignored) {
                }
            }
        }, "tts-hold").start();
    }

    /** Pozivalac dobija sirove PCM16LE bajtove kako pristižu. */
    public interface Sink {
        void onChunk(byte[] data, int length) throws IOException;

        boolean cancelled();
    }

    /**
     * Strimuje /tts odgovor u sink. Vraća broj bajtova; baca IOException na mrežnu grešku
     * ili non-200 odgovor (poruka sadrži telo odgovora radi dijagnostike).
     */
    public static int streamPcm(String url, int connectTimeoutMs, int readTimeoutMs, Sink sink)
            throws IOException {
        // 503 = server je pun; sačekaj i probaj još jednom umesto da utterance pukne
        for (int attempt = 0; ; attempt++) {
            try {
                return streamPcmOnce(url, connectTimeoutMs, readTimeoutMs, sink);
            } catch (IOException e) {
                boolean busy = e.getMessage() != null && e.getMessage().startsWith("HTTP 503");
                if (!busy || attempt >= 2) {
                    throw e;
                }
                try {
                    Thread.sleep(400L * (attempt + 1));
                } catch (InterruptedException ie) {
                    Thread.currentThread().interrupt();
                    throw e;
                }
            }
        }
    }

    private static int streamPcmOnce(String url, int connectTimeoutMs, int readTimeoutMs, Sink sink)
            throws IOException {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(connectTimeoutMs);
            c.setReadTimeout(readTimeoutMs);
            c.setRequestProperty("Accept", "application/octet-stream");
            int code = c.getResponseCode();
            if (code != 200) {
                String body = readAll(c.getErrorStream());
                throw new IOException("HTTP " + code + ": " + body);
            }
            InputStream in = c.getInputStream();
            byte[] buf = new byte[8192];
            int total = 0;
            int n;
            while ((n = in.read(buf)) > 0) {
                if (sink != null && sink.cancelled()) {
                    break;
                }
                if (sink != null) {
                    sink.onChunk(buf, n);
                }
                total += n;
            }
            in.close();
            return total;
        } finally {
            if (c != null) {
                c.disconnect();
            }
        }
    }

    public static String fetchText(String url, int timeoutMs) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        try {
            c.setConnectTimeout(timeoutMs);
            c.setReadTimeout(timeoutMs);
            int code = c.getResponseCode();
            String body = readAll(code == 200 ? c.getInputStream() : c.getErrorStream());
            return code + " " + body;
        } finally {
            c.disconnect();
        }
    }

    private static String readAll(InputStream in) throws IOException {
        if (in == null) {
            return "";
        }
        ByteArrayOutputStream bo = new ByteArrayOutputStream();
        byte[] b = new byte[4096];
        int n;
        while ((n = in.read(b)) > 0) {
            bo.write(b, 0, n);
        }
        in.close();
        return bo.toString("UTF-8");
    }
}
