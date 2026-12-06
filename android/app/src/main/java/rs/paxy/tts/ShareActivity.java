package rs.paxy.tts;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;

/** Share / PROCESS_TEXT: otvara ekran za čitanje (tekst ili cela strana ako je u pitanju link). */
public class ShareActivity extends Activity {

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        String text = extractText(getIntent());
        if (text == null || text.trim().isEmpty()) {
            finish();
            return;
        }
        String t = text.trim();
        if (t.startsWith("http://") || t.startsWith("https://")) {
            ReadActivity.open(this, t, null);
        } else {
            ReadActivity.open(this, null, t);
        }
        finish();
    }

    private static String extractText(Intent i) {
        if (i == null) {
            return null;
        }
        CharSequence txt = i.getCharSequenceExtra(Intent.EXTRA_TEXT);
        if (txt == null) {
            txt = i.getCharSequenceExtra(Intent.EXTRA_PROCESS_TEXT);
        }
        return txt == null ? null : txt.toString();
    }
}
