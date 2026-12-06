package rs.paxy.tts;

import android.content.SharedPreferences;
import android.media.AudioFormat;
import android.speech.tts.SynthesisCallback;
import android.speech.tts.SynthesisRequest;
import android.speech.tts.TextToSpeech;
import android.speech.tts.TextToSpeechService;
import android.util.Log;

import java.io.IOException;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Sistemski TTS engine: svaku rečenicu šalje PaxyTTS serveru i vraća PCM16 24 kHz
 * framework-u. Time glas postaje dostupan u svakoj aplikaciji koja koristi TTS.
 */
public class PaxyTtsService extends TextToSpeechService {

    static final String TAG = "PaxyTts";
    static final String PREFS = "paxytts";
    static final String KEY_URL = "server_url";
    static final String KEY_VOICE = "voice";

    private final AtomicBoolean stop = new AtomicBoolean(false);

    private String baseUrl() {
        SharedPreferences p = getSharedPreferences(PREFS, MODE_PRIVATE);
        TtsClient.API_TOKEN = p.getString("api_token", TtsClient.DEFAULT_TOKEN);
        return p.getString(KEY_URL, TtsClient.DEFAULT_BASE);
    }

    private String voice() {
        SharedPreferences p = getSharedPreferences(PREFS, MODE_PRIVATE);
        return p.getString(KEY_VOICE, "dragana");
    }

    @Override
    protected int onIsLanguageAvailable(String lang, String country, String variant) {
        if (lang == null) {
            return TextToSpeech.LANG_NOT_SUPPORTED;
        }
        String l = lang.toLowerCase();
        if (l.startsWith("sr") || l.startsWith("hr") || l.startsWith("bs")
                || l.startsWith("en") || l.startsWith("sh")) {
            return TextToSpeech.LANG_AVAILABLE;
        }
        return TextToSpeech.LANG_NOT_SUPPORTED;
    }

    @Override
    protected String[] onGetLanguage() {
        return new String[]{"srp", "SRB", ""};
    }

    @Override
    protected int onLoadLanguage(String lang, String country, String variant) {
        return onIsLanguageAvailable(lang, country, variant);
    }

    @Override
    protected void onStop() {
        stop.set(true);
    }

    @Override
    protected void onSynthesizeText(SynthesisRequest request, SynthesisCallback callback) {
        stop.set(false);
        final String text = request.getCharSequenceText() == null
                ? "" : request.getCharSequenceText().toString();
        List<String> parts = TtsClient.splitSentences(text);
        if (parts.isEmpty()) {
            callback.error();
            return;
        }
        if (callback.start(TtsClient.SAMPLE_RATE, AudioFormat.ENCODING_PCM_16BIT, 1) != TextToSpeech.SUCCESS) {
            Log.w(TAG, "callback.start nije uspeo");
            return;
        }
        int max = callback.getMaxBufferSize();
        final String base = baseUrl();
        final String voice = voice();
        try {
            for (String part : parts) {
                if (stop.get()) {
                    break;
                }
                final String url = TtsClient.buildUrl(base, part, voice, "pcm16");
                final int cap = max;
                TtsClient.streamPcm(url, 4000, 30000, new TtsClient.Sink() {
                    @Override
                    public void onChunk(byte[] data, int length) {
                        // framework traži da se poštuje maxBufferSize
                        int off = 0;
                        while (off < length) {
                            int n = Math.min(cap, length - off);
                            callback.audioAvailable(data, off, n);
                            off += n;
                        }
                    }

                    @Override
                    public boolean cancelled() {
                        return stop.get();
                    }
                });
            }
            callback.done();
        } catch (IOException e) {
            Log.e(TAG, "greška u sintezi: " + e.getMessage(), e);
            callback.error();
        }
    }
}
