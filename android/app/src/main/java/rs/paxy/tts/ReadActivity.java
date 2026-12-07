package rs.paxy.tts;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.view.Gravity;
import android.view.WindowManager;
import android.view.View;
import android.view.ViewGroup;
import android.os.Handler;
import android.os.Looper;
import android.widget.ArrayAdapter;
import android.widget.CheckBox;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.SeekBar;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.List;

/** Prikaz rečenica koje se čitaju + skip + slajder kroz tekst. */
public class ReadActivity extends Activity implements Reader.Listener {

    public static final String EXTRA_URL = "url";
    public static final String EXTRA_TEXT = "text";
    public static final String EXTRA_TITLE = "title";

    private Reader reader;
    private boolean autoPlayOnSentences;
    private final List<String> items = new ArrayList<>();
    private ArrayAdapter<String> adapter;
    private ListView list;
    private SeekBar seek;
    private TextView status;
    private Button playPause;
    private int current = -1;
    private boolean dragging;
    private String base1 = TtsClient.DEFAULT_BASE;
    private final Handler holdTimer = new Handler(Looper.getMainLooper());
    private final Runnable holdTick = new Runnable() {
        @Override
        public void run() {
            TtsClient.hold(base1, 20);          // drži PC budnim dok je ekran otvoren
            holdTimer.postDelayed(this, 180000);
        }
    };

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setTitle("PaxyTTS — čitanje");

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);

        status = new TextView(this);
        status.setPadding(28, 18, 28, 6);
        status.setText("Pripremam…");
        root.addView(status);

        // ---- brzina čitanja ----
        LinearLayout speedRow = new LinearLayout(this);
        speedRow.setGravity(Gravity.CENTER_VERTICAL);
        speedRow.setPadding(28, 4, 28, 4);

        TextView speedLbl = new TextView(this);
        speedLbl.setText("Brzina");
        speedRow.addView(speedLbl);

        final TextView speedVal = new TextView(this);
        speedVal.setText("1,00×");
        speedVal.setPadding(16, 0, 16, 0);

        final SeekBar speedBar = new SeekBar(this);
        speedBar.setMax(30);                       // 0,50 – 2,00 korak 0,05
        int savedSpeed = Math.round(getSharedPreferences(PaxyTtsService.PREFS, MODE_PRIVATE)
                .getFloat("rate", 1.0f) * 20f);
        speedBar.setProgress(Math.max(0, Math.min(30, savedSpeed - 10)));
        speedRow.addView(speedBar, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        speedRow.addView(speedVal);
        root.addView(speedRow);

        speedBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar sb, int progress, boolean fromUser) {
                float rate = 0.5f + progress * 0.05f;
                speedVal.setText(String.format(java.util.Locale.US, "%.2f×", rate));
                if (fromUser) {
                    reader.setSpeed(rate);
                    getSharedPreferences(PaxyTtsService.PREFS, MODE_PRIVATE).edit()
                            .putFloat("rate", rate).apply();
                }
            }

            @Override
            public void onStartTrackingTouch(SeekBar sb) {
            }

            @Override
            public void onStopTrackingTouch(SeekBar sb) {
            }
        });

        final CheckBox keepAwake = new CheckBox(this);
        keepAwake.setText("Ne gasi ekran telefona dok čitam");
        keepAwake.setChecked(true);
        keepAwake.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (keepAwake.isChecked()) {
                    getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                    TtsClient.hold(base1, 20);
                    holdTimer.removeCallbacks(holdTick);
                    holdTimer.postDelayed(holdTick, 180000);
                } else {
                    getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                    holdTimer.removeCallbacks(holdTick);
                    TtsClient.hold(base1, 0);
                }
            }
        });
        root.addView(keepAwake);

        seek = new SeekBar(this);
        seek.setMax(1);
        root.addView(seek, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout bar = new LinearLayout(this);
        bar.setGravity(Gravity.CENTER);
        bar.setPadding(12, 0, 12, 6);

        Button prev = new Button(this);
        prev.setText("⏮");
        prev.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                reader.prev();
            }
        });

        playPause = new Button(this);
        playPause.setText("⏸");
        playPause.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (reader.isPlaying()) {
                    reader.pause();
                } else {
                    startPlaybackService();
                    reader.play();
                }
            }
        });

        Button next = new Button(this);
        next.setText("⏭");
        next.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                reader.next();
            }
        });

        Button stop = new Button(this);
        stop.setText("■");
        stop.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                try {
                    android.content.Intent i = new android.content.Intent(
                            ReadActivity.this, PlaybackService.class);
                    i.setAction(PlaybackService.ACTION_STOP);
                    startService(i);          // servis uradi stop + skloni notifikaciju + ugasi se
                } catch (Exception ignored) {
                    reader.stop();
                }
                finish();
            }
        });

        bar.addView(prev);
        bar.addView(playPause);
        bar.addView(next);
        bar.addView(stop);
        root.addView(bar);

        list = new ListView(this);
        adapter = new ArrayAdapter<String>(this, android.R.layout.simple_list_item_1, items) {
            @Override
            public View getView(int position, View convertView, ViewGroup parent) {
                TextView tv = (TextView) super.getView(position, convertView, parent);
                boolean isCur = position == current;
                tv.setBackgroundColor(isCur ? Color.parseColor("#FFF0B3") : Color.TRANSPARENT);
                tv.setTextColor(isCur ? Color.BLACK : Color.parseColor("#444444"));
                tv.setPadding(28, 14, 28, 14);
                return tv;
            }
        };
        list.setAdapter(adapter);
        list.setOnItemClickListener(new android.widget.AdapterView.OnItemClickListener() {
            @Override
            public void onItemClick(android.widget.AdapterView<?> parent, View view, int position, long id) {
                startPlaybackService();
                reader.playFrom(position);
            }
        });
        root.addView(list, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        // ---- kredit modelu: Chatterbox (Resemble AI), MIT ----
        TextView credit = new TextView(this);
        credit.setText("Glas: Chatterbox (Resemble AI) · github.com/resemble-ai/chatterbox");
        credit.setTextSize(11);
        credit.setTextColor(Color.parseColor("#888888"));
        credit.setPadding(28, 2, 28, 6);
        credit.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                try {
                    startActivity(new android.content.Intent(android.content.Intent.ACTION_VIEW,
                            android.net.Uri.parse("https://github.com/resemble-ai/chatterbox")));
                } catch (Exception ignored) {
                }
            }
        });
        root.addView(credit);

        seek.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar sb, int progress, boolean fromUser) {
                if (fromUser && progress < items.size()) {
                    status.setText("Rečenica " + (progress + 1) + "/" + items.size());
                }
            }

            @Override
            public void onStartTrackingTouch(SeekBar sb) {
                dragging = true;
            }

            @Override
            public void onStopTrackingTouch(SeekBar sb) {
                dragging = false;
                startPlaybackService();
                reader.playFrom(sb.getProgress());
            }
        });

        setContentView(root);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);   // ekran ne spava dok čita
        reader = ReaderHolder.get(this);
        if (android.os.Build.VERSION.SDK_INT >= 33) {
            try {
                requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 7);
            } catch (Exception ignored) {
            }
        }

        TtsClient.API_TOKEN = getSharedPreferences(PaxyTtsService.PREFS, MODE_PRIVATE)
                .getString("api_token", TtsClient.DEFAULT_TOKEN);
        String base = getSharedPreferences(PaxyTtsService.PREFS, MODE_PRIVATE)
                .getString(PaxyTtsService.KEY_URL, TtsClient.DEFAULT_BASE);
        String voice = getSharedPreferences(PaxyTtsService.PREFS, MODE_PRIVATE)
                .getString(PaxyTtsService.KEY_VOICE, "dragana");
        reader.setBase(base);
        reader.setVoice(voice);
        reader.setSpeed(getSharedPreferences(PaxyTtsService.PREFS, MODE_PRIVATE)
                .getFloat("rate", 1.0f));
        base1 = base;
        TtsClient.hold(base, 20);
        holdTimer.postDelayed(holdTick, 180000);

        String url = getIntent().getStringExtra(EXTRA_URL);
        String text = getIntent().getStringExtra(EXTRA_TEXT);
        if (url != null && !url.isEmpty()) {
            autoPlayOnSentences = true;
            reader.loadUrl(url);
        } else if (text != null && !text.isEmpty()) {
            autoPlayOnSentences = true;
            reader.setText(text);
            startPlaybackService();
            reader.play();
        } else if (!reader.getSentences().isEmpty()) {
            // vraćamo se na već učitano čitanje (iz pozadine ili iz notifikacije)
            items.clear();
            items.addAll(reader.getSentences());
            adapter.notifyDataSetChanged();
            seek.setMax(Math.max(1, items.size() - 1));
            current = reader.getIndex();
            seek.setProgress(current);
            adapter.notifyDataSetChanged();
            status.setText("Rečenica " + (current + 1) + "/" + items.size());
        } else {
            status.setText("Nema teksta.");
        }
    }

    // ---------- Reader.Listener ----------

    @Override
    public void onSentences(List<String> sentences) {
        items.clear();
        items.addAll(sentences);
        adapter.notifyDataSetChanged();
        seek.setMax(Math.max(1, items.size() - 1));
        seek.setProgress(0);
        status.setText(items.size() + " rečenica — spremno");
        if (autoPlayOnSentences && !items.isEmpty()) {
            autoPlayOnSentences = false;
            startPlaybackService();
            reader.play();
        }
    }

    @Override
    public void onSentenceStart(int index) {
        current = index;
        adapter.notifyDataSetChanged();
        // skroluj samo ako rečenica nije već na ekranu — da lista ne beži pod prstom
        int first = list.getFirstVisiblePosition();
        int last = list.getLastVisiblePosition();
        if (index < first || index > last - 1) {
            list.setSelection(Math.max(0, index - 2));
        }
        if (!dragging) {
            seek.setProgress(index);
        }
        status.setText("Rečenica " + (index + 1) + "/" + items.size());
    }

    @Override
    public void onProgress(int index, float fraction) {
        int pct = Math.round(fraction * 100);
        status.setText("Rečenica " + (index + 1) + "/" + items.size() + "  •  " + pct + "%");
    }

    @Override
    public void onState(int state) {
        if (state == Reader.STATE_PAUSED || state == Reader.STATE_IDLE) {
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } else {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        }
        if (state == Reader.STATE_PLAYING) {
            playPause.setText("⏸");
        } else if (state == Reader.STATE_PAUSED) {
            playPause.setText("▶");
        } else if (state == Reader.STATE_IDLE) {
            playPause.setText("▶");
        } else if (state == Reader.STATE_BUFFERING) {
            playPause.setText("…");
        }
    }

    @Override
    public void onError(String message) {
        status.setText(message);
    }

    @Override
    public void onDone() {
        status.setText("Kraj čitanja.");
        playPause.setText("▶");
    }

    @Override
    protected void onStart() {
        super.onStart();
        reader.addListener(this);
    }

    @Override
    protected void onStop() {
        reader.removeListener(this);
        super.onStop();
    }

    /** Podiže foreground servis da čitanje nastavi i u pozadini / sa ugašenim ekranom. */
    private void startPlaybackService() {
        try {
            android.content.Intent i = new android.content.Intent(this, PlaybackService.class);
            i.setAction(PlaybackService.ACTION_PLAY);
            if (android.os.Build.VERSION.SDK_INT >= 26) {
                startForegroundService(i);
            } else {
                startService(i);
            }
        } catch (Exception e) {
            if (status != null) {
                status.setText("Servis za pozadinu nije dostupan: " + e.getMessage());
            }
        }
    }

    @Override
    protected void onDestroy() {
        holdTimer.removeCallbacks(holdTick);
        TtsClient.hold(base1, 2);        // posle zatvaranja: još 2 min pa može u sleep
        // reprodukcija se NE prekida — njom upravlja PlaybackService
        super.onDestroy();
    }

    /** Pomoć za ostale ekrane. */
    public static void open(Activity from, String url, String text) {
        Intent i = new Intent(from, ReadActivity.class);
        if (url != null) {
            i.putExtra(EXTRA_URL, url);
        }
        if (text != null) {
            i.putExtra(EXTRA_TEXT, text);
        }
        from.startActivity(i);
    }
}
