package rs.paxy.tts;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;

/**
 * Drži čitanje živim kad aplikacija ode u pozadinu ili se ekran ugasi.
 * Foreground servis sa notifikacijom (pauza / dalje / stop), a sam Reader je jedinstven za ceo proces.
 */
public class PlaybackService extends Service implements Reader.Listener {

    public static final String ACTION_PLAY = "rs.paxy.tts.PLAY";
    public static final String ACTION_PAUSE = "rs.paxy.tts.PAUSE";
    public static final String ACTION_NEXT = "rs.paxy.tts.NEXT";
    public static final String ACTION_PREV = "rs.paxy.tts.PREV";
    public static final String ACTION_STOP = "rs.paxy.tts.STOP";

    private static final String CH = "paxytts_playback";
    private static final int NID = 42;

    private Reader reader;
    private NotificationManager nm;
    private volatile boolean stopping;

    @Override
    public void onCreate() {
        super.onCreate();
        reader = ReaderHolder.get(this);
        reader.addListener(this);
        nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel ch = new NotificationChannel(CH, "Čitanje", NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            nm.createNotificationChannel(ch);
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String a = intent == null ? null : intent.getAction();
        if (a != null) {
            switch (a) {
                case ACTION_PLAY:
                    reader.play();
                    break;
                case ACTION_PAUSE:
                    reader.pause();
                    break;
                case ACTION_NEXT:
                    reader.next();
                    break;
                case ACTION_PREV:
                    reader.prev();
                    break;
                case ACTION_STOP:
                    stopAll();                   // stop = nema vise rada u pozadini
                    return START_NOT_STICKY;
                default:
                    break;
            }
        }
        startForeground(NID, build());
        return START_NOT_STICKY;   // servis se ne ozivljava sam; radi samo dok traje play/pauza
    }

    private PendingIntent pi(String action) {
        Intent i = new Intent(this, PlaybackService.class).setAction(action);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        return PendingIntent.getService(this, action.hashCode(), i, flags);
    }

    private Notification build() {
        Notification.Builder b = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CH)
                : new Notification.Builder(this);

        int total = reader.getTotal();
        int idx = reader.getIndex() + 1;
        String title = total > 0 ? "Čitanje " + idx + "/" + total : "PaxyTTS";
        String text = reader.isPlaying() ? "Čita…" : "Pauza";

        Intent open = new Intent(this, ReadActivity.class);
        int oflags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            oflags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent openPi = PendingIntent.getActivity(this, 1, open, oflags);

        b.setSmallIcon(android.R.drawable.ic_media_play)
                .setContentTitle(title)
                .setContentText(text)
                .setContentIntent(openPi)
                .setOngoing(true)   // dok servis radi, notifikacija je uvek vidljiva i stalna
                .setOnlyAlertOnce(true)
                .addAction(new Notification.Action.Builder(
                        android.R.drawable.ic_media_previous, "Nazad", pi(ACTION_PREV)).build())
                .addAction(new Notification.Action.Builder(
                        reader.isPlaying() ? android.R.drawable.ic_media_pause : android.R.drawable.ic_media_play,
                        reader.isPlaying() ? "Pauza" : "Pusti", pi(reader.isPlaying() ? ACTION_PAUSE : ACTION_PLAY)).build())
                .addAction(new Notification.Action.Builder(
                        android.R.drawable.ic_media_next, "Dalje", pi(ACTION_NEXT)).build())
                .addAction(new Notification.Action.Builder(
                        android.R.drawable.ic_menu_close_clear_cancel, "Stop", pi(ACTION_STOP)).build());
        return b.build();
    }

    /** Zaustavlja reprodukciju, sklanja notifikaciju i gasi servis. */
    private void stopAll() {
        stopping = true;                 // nijedan kasni callback ne sme ponovo da postavi notifikaciju
        try {
            reader.removeListener(this);
            reader.stop();
        } catch (Exception ignored) {
        }
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                stopForeground(STOP_FOREGROUND_REMOVE);
            } else {
                stopForeground(true);
            }
        } catch (Exception ignored) {
        }
        if (nm != null) {
            nm.cancel(NID);              // skloni i običnu (ne-foreground) notifikaciju
        }
        stopSelf();
    }

    private void refresh() {
        if (stopping || nm == null) {
            return;
        }
        nm.notify(NID, build());
    }

    // ---------- Reader.Listener ----------

    @Override
    public void onSentences(java.util.List<String> sentences) {
        refresh();
    }

    @Override
    public void onSentenceStart(int index) {
        refresh();
    }

    @Override
    public void onProgress(int index, float fraction) {
        // ne osvežavamo na svaki procenat — dovoljno je po rečenici
    }

    @Override
    public void onState(int state) {
        refresh();
    }

    @Override
    public void onError(String message) {
    }

    @Override
    public void onDone() {
        stopAll();           // kraj teksta: app ne ostaje u pozadini
    }

    @Override
    public void onDestroy() {
        stopping = true;
        if (reader != null) {
            reader.removeListener(this);
        }
        if (nm != null) {
            nm.cancel(NID);
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
