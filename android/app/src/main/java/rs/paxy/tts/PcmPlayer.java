package rs.paxy.tts;

import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioTrack;

import java.io.ByteArrayOutputStream;
import java.io.IOException;

/** Pušta PCM16 mono 24 kHz (ono što server vraća uz fmt=pcm16). */
public class PcmPlayer {

    private AudioTrack track;
    private volatile boolean cancelled;

    public void play(final String url) {
        cancelled = false;
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    ByteArrayOutputStream bo = new ByteArrayOutputStream();
                    TtsClient.streamPcm(url, 4000, 30000, new TtsClient.Sink() {
                        @Override
                        public void onChunk(byte[] data, int length) {
                            bo.write(data, 0, length);
                        }

                        @Override
                        public boolean cancelled() {
                            return cancelled;
                        }
                    });
                    byte[] pcm = bo.toByteArray();
                    if (pcm.length == 0) {
                        return;
                    }
                    int minBuf = AudioTrack.getMinBufferSize(TtsClient.SAMPLE_RATE,
                            AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT);
                    int bufSize = Math.max(minBuf, 16384);
                    track = new AudioTrack.Builder()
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
                            .setBufferSizeInBytes(bufSize)
                            .build();
                    track.play();
                    int off = 0;
                    while (off < pcm.length && !cancelled) {
                        int n = track.write(pcm, off, Math.min(bufSize, pcm.length - off));
                        if (n <= 0) {
                            break;
                        }
                        off += n;
                    }
                    try {
                        Thread.sleep(150);
                    } catch (InterruptedException ignored) {
                    }
                    stop();
                } catch (IOException e) {
                    android.util.Log.e("PaxyTts", "player: " + e.getMessage());
                }
            }
        }, "pcm-player").start();
    }

    public void stop() {
        cancelled = true;
        if (track != null) {
            try {
                track.stop();
            } catch (IllegalStateException ignored) {
            }
            track.release();
            track = null;
        }
    }
}
