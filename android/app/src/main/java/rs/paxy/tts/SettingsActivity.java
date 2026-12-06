package rs.paxy.tts;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.os.Bundle;
import android.text.InputType;
import android.view.View;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;

/** Podešavanja: URL servera, glas, test sinteze i prečica ka sistemskom izboru TTS engine-a. */
public class SettingsActivity extends Activity {

    private static final String[] VOICES = {
            "dragana", "presenter", "businessman", "instructor", "librarian",
            "student", "vendor", "girl", "fisherman"
    };

    private EditText urlField;
    private EditText tokenField;
    private Spinner voiceSpinner;
    private TextView status;
    private final PcmPlayer player = new PcmPlayer();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        SharedPreferences prefs = getSharedPreferences(PaxyTtsService.PREFS, MODE_PRIVATE);

        ScrollView scroll = new ScrollView(this);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(48, 48, 48, 48);
        scroll.addView(root);

        TextView title = new TextView(this);
        title.setText("PaxyTTS — srpski glas (StyleTTS2, lokalno)");
        title.setTextSize(20);
        title.setPadding(0, 0, 0, 24);
        root.addView(title);

        TextView urlLabel = new TextView(this);
        urlLabel.setText("Adresa servera:");
        root.addView(urlLabel);

        urlField = new EditText(this);
        urlField.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        urlField.setText(prefs.getString(PaxyTtsService.KEY_URL, TtsClient.DEFAULT_BASE));
        root.addView(urlField);

        tokenField = new EditText(this);
        tokenField.setHint("API token (mora da se poklapa sa serverom)");
        tokenField.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        tokenField.setText(prefs.getString("api_token", TtsClient.DEFAULT_TOKEN));
        root.addView(tokenField);

        TextView voiceLabel = new TextView(this);
        voiceLabel.setText("Glas:");
        root.addView(voiceLabel);

        voiceSpinner = new Spinner(this);
        ArrayAdapter<String> ad = new ArrayAdapter<>(this,
                android.R.layout.simple_spinner_dropdown_item, VOICES);
        voiceSpinner.setAdapter(ad);
        String cur = prefs.getString(PaxyTtsService.KEY_VOICE, "dragana");
        for (int i = 0; i < VOICES.length; i++) {
            if (VOICES[i].equals(cur)) {
                voiceSpinner.setSelection(i);
                break;
            }
        }
        root.addView(voiceSpinner);

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        buttons.setPadding(0, 24, 0, 24);
        root.addView(buttons);

        Button save = new Button(this);
        save.setText("Sačuvaj");
        save.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                savePrefs();
                setStatus("Sačuvano: " + urlField.getText() + " / " + voiceSpinner.getSelectedItem());
            }
        });
        buttons.addView(save);

        Button test = new Button(this);
        test.setText("Test");
        test.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                savePrefs();
                runTest();
            }
        });
        buttons.addView(test);

        Button stop = new Button(this);
        stop.setText("Stop");
        stop.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                player.stop();
                setStatus("Zaustavljeno.");
            }
        });
        buttons.addView(stop);

        Button sys = new Button(this);
        sys.setText("Sistemski TTS izbor");
        sys.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                try {
                    startActivity(new Intent("com.android.settings.TTS_SETTINGS"));
                } catch (Exception e) {
                    startActivity(new Intent(android.provider.Settings.ACTION_SETTINGS));
                }
            }
        });
        root.addView(sys);

        final EditText readUrlField = new EditText(this);
        readUrlField.setHint("https://… (adresa strane koju hoćeš da čitaš)");
        readUrlField.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        root.addView(readUrlField);

        Button readUrlBtn = new Button(this);
        readUrlBtn.setText("Čitaj URL");
        readUrlBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                savePrefs();
                String u = readUrlField.getText().toString().trim();
                if (!(u.startsWith("http://") || u.startsWith("https://"))) {
                    setStatus("Adresa mora počinjati sa http:// ili https://");
                    return;
                }
                ReadActivity.open(SettingsActivity.this, u, null);
            }
        });
        root.addView(readUrlBtn);

        status = new TextView(this);
        status.setTextColor(Color.DKGRAY);
        status.setPadding(0, 24, 0, 0);
        status.setText("Izaberi „PaxyTTS (srpski)“ u: Settings → System → Languages & input → "
                + "Text-to-speech output. Za čitanje u drugim aplikacijama koristi njihov "
                + "„Read aloud“, ili označi tekst → Share → „Čitaj PaxyTTS-om“.");
        root.addView(status);

        setContentView(scroll);
    }

    private void savePrefs() {
        SharedPreferences.Editor e = getSharedPreferences(PaxyTtsService.PREFS, MODE_PRIVATE).edit();
        e.putString(PaxyTtsService.KEY_URL, urlField.getText().toString().trim());
        e.putString(PaxyTtsService.KEY_VOICE, String.valueOf(voiceSpinner.getSelectedItem()));
        e.putString("api_token", tokenField.getText().toString().trim());
        e.apply();
        TtsClient.API_TOKEN = tokenField.getText().toString().trim();
    }

    private void setStatus(String s) {
        if (status != null) {
            status.setText(s);
        }
    }

    private void runTest() {
        final String base = urlField.getText().toString().trim();
        final String voice = String.valueOf(voiceSpinner.getSelectedItem());
        setStatus("Proveravam server…");
        new Thread(new Runnable() {
            @Override
            public void run() {
                String health;
                try {
                    health = TtsClient.fetchText(TtsClient.healthUrl(base), 5000);
                } catch (Exception e) {
                    health = "greška: " + e.getMessage();
                }
                final String h = health;
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        setStatus("Server: " + h + "\nPuštam test…");
                    }
                });
                String url = TtsClient.buildUrl(base,
                        "Zdravo. Ovo je test PaxyTTS glasa na srpskom jeziku.", voice, "pcm16");
                player.play(url);
            }
        }, "tts-test").start();
    }

    @Override
    protected void onDestroy() {
        player.stop();
        super.onDestroy();
    }
}
