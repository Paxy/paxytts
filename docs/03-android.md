# 3. Android — a real system TTS engine

The app is deliberately small: no UI framework, no dependencies beyond `org.json` from the platform.

Two halves:

- **`PaxyTtsService`** — a `TextToSpeechService`. Once installed and selected, every app on the phone can speak
  through it (Chrome, Kindle, "Select to Speak", accessibility features…). It forwards each utterance to the gateway
  as `fmt=pcm16` and streams the PCM into the framework's `SynthesisCallback`.
- **`PlaybackService`** — a foreground service (media playback type, with a notification that has prev/pause/next/stop).
  Playback therefore continues when the app goes to the background, the screen turns off, or the activity is destroyed;
  reopening the screen re-attaches to the same reader and keeps the sentence position.
  The service runs **only** while playback is playing or paused: stop (or reaching the end of the text) removes the
  notification and shuts the service down (`START_NOT_STICKY`, `stopForeground(STOP_FOREGROUND_REMOVE)`), so the app
  does not linger in the background afterwards.
- **reader screen** — for long texts and web pages: sentence list, current sentence highlighted, ⏮ ⏸ ⏭ ■, seek bar,
  tap-to-jump, prefetch of the next sentence, screen + wake lock, and a `/hold` call so the GPU box stays awake.

## 3.1 Build

Requirements: JDK 17, Android SDK (platform 34, build-tools 34.0.0), Gradle 8.7.

```bash
cd android
export ANDROID_HOME=$HOME/Android/Sdk        # or wherever your SDK is
gradle testDebugUnitTest assembleDebug
# -> app/build/outputs/apk/debug/paxytts-<version>.apk
```

`local.properties` with `sdk.dir=…` also works if you prefer that.

Before building, set your own defaults in
`app/src/main/java/rs/paxy/tts/TtsClient.java`:

```java
public static final String DEFAULT_BASE  = "http://192.168.1.10:8790";  // your gateway
public static final String DEFAULT_TOKEN = "CHANGE_ME";                 // your token
```

Both can be changed at runtime in **Podešavanja / Settings** — the APK does not need a rebuild for a new token.

Install: `adb install -r app/build/outputs/apk/debug/paxytts-*.apk`, or drop the APK on any web server and open
the link on the phone.

## 3.2 The three things that make the engine appear in the list

An engine that is installed but invisible is the classic failure. All three are required:

```xml
<service
    android:name=".PaxyTtsService"
    android:exported="true"
    android:directBootAware="true"
    android:permission="android.permission.BIND_TTS_SERVICE">
    <intent-filter>
        <action android:name="android.intent.action.TTS_SERVICE" />
        <category android:name="android.intent.category.DEFAULT" />   <!-- ← the usual culprit -->
    </intent-filter>
    <meta-data android:name="android.speech.tts" android:resource="@xml/tts_engine" />
</service>
```

1. `action.TTS_SERVICE` **and** `category.DEFAULT` — the framework queries with `MATCH_DEFAULT_ONLY`, so a filter
   without `CATEGORY_DEFAULT` never matches. (`dumpsys package` will happily list your service in the resolver table,
   which is why this is so confusing.)
2. `android:directBootAware="true"` — the settings UI queries engines before the first unlock.
3. `BIND_TTS_SERVICE` permission + `@xml/tts_engine` metadata.

Then **reboot the phone**: Settings caches the engine list. After that:
*Settings → System → Languages & input → Text-to-speech output → Preferred engine*.

## 3.3 Using it

**Anywhere in the system (recommended for articles):** *Settings → Accessibility → Select to Speak*, enable it,
then tap the floating button and select text in any app. It uses the system engine — i.e. this one.

Chrome's own "Listen to this page" is rolled out by region and may simply not exist on your build; Select to Speak
is the reliable system-wide route.

**Long text / web page:** share a link to the app (`⋮ → Share → your app`) or paste a URL into *Čitaj URL*.
The reader then shows every sentence; the current one is highlighted, the list auto-scrolls only when the sentence
leaves the screen, ⏭/⏮ skip, the seek bar jumps, and the next sentence is synthesised while the current one plays.

**Speed:** the slider on the reader screen changes playback rate only — the audio is not re-synthesised, so switching is
instant and works on any cached sentence. The *system engine* path (Select to Speak, other apps) plays PCM as delivered,
so Android's own speech-rate setting has no effect there; use the in-app reader when you want to change pace.

**Battery:** if the OS cuts audio after the screen has been off for a while, exclude the app from battery
optimisation: *Settings → Apps → <app> → Battery → Unrestricted*.

## 3.4 Settings

| Field | Meaning |
|---|---|
| Server URL | gateway base URL, e.g. `http://192.168.1.10:8790` (no trailing `/tts`) |
| API token | shared secret from the gateway (`/etc/paxytts/token`) |
| Voice | engine-dependent preset name, sent as `&voice=` (used by the CPU fallback engine) |
| Ne gasi ekran | keep the phone screen awake while reading (also sends `/hold` to the gateway) |
| Brzina | reading speed, 0.50×–2.00× in 0.05 steps, applied with `AudioTrack.setPlaybackParams` (pitch preserved), remembered across sessions |

Status line under the fields shows the result of the test request — useful for a first setup on a new network.

## 3.5 Implementation notes (the parts that were not obvious)

- **Sentence-per-utterance**: the engine sends one request per sentence, so the first audio arrives in ~1 s instead
  of waiting for the whole paragraph. `splitSentences()` splits on `. ! ?` only, skips decimal points, and merges
  fragments shorter than 15 characters.
- **Prefetch** is a single background thread with a *window*: it keeps up to `LOOKAHEAD` (4) sentences ahead of the
  playhead in the cache, one HTTP request in flight at a time (the server's queue is bounded, so flooding it would
  only cause 503s). Playback waits for the index it needs instead of issuing a duplicate request. Short sentences are
  the hard case — a 1 s line can finish before the next one is synthesised — hence the window, not a single lookahead.
- Audio is kept **by sentence index** — not in a FIFO queue. A queue
  would hand you audio of a sentence you just skipped while its request was in flight.
- **Generation counter**: every play/seek/pause/stop bumps a counter; worker threads check it before playing and all
  UI callbacks verify it before touching the list. Without that, a skipped sentence keeps playing over the new one
  and the highlight jumps around.
- **Silence trimming on the server** plus a small `AudioTrack` write loop gives back-to-back sentences with a
  ~100 ms gap instead of ~400 ms.
- **`/page` on the gateway**, not on the phone: no JS engine in the app, no reader heuristics in Java, one place to
  fix extraction.
