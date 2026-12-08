package rs.paxy.tts;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Update check against the project's GitHub releases.
 *
 * Deliberately dependency-free: the release JSON is read with a handful of small helpers instead of
 * org.json, so the parsing runs in plain JVM unit tests and the app needs no runtime dependency.
 */
public class UpdateChecker {

    public static final String LATEST_RELEASE =
            "https://api.github.com/repos/Paxy/paxytts/releases/latest";

    /** One GitHub release, reduced to what the app needs. */
    public static class Release {
        public String tag;        // "v1.0.4"
        public String version;    // "1.0.4"  (tag without the leading v)
        public String apkUrl;     // direct download of the .apk asset
        public String htmlUrl;    // release page, for a browser fallback

        @Override
        public String toString() {
            return "Release{" + tag + ", " + apkUrl + "}";
        }
    }

    public interface Callback {
        void onResult(Release release, String error);
    }

    private UpdateChecker() {}

    /** Network on a worker thread; the callback is posted by the caller. */
    public static void check(final String currentVersion, final Callback cb) {
        Thread t = new Thread(() -> {
            try {
                cb.onResult(fetch(LATEST_RELEASE), null);
            } catch (Throwable e) {
                cb.onResult(null, e.getClass().getSimpleName()
                        + (e.getMessage() == null ? "" : ": " + e.getMessage()));
            }
        }, "update-check");
        t.setDaemon(true);
        t.start();
    }

    static Release fetch(String url) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        try {
            c.setConnectTimeout(8000);
            c.setReadTimeout(8000);
            c.setRequestProperty("Accept", "application/vnd.github+json");
            c.setRequestProperty("User-Agent", "PaxyTTS");
            int code = c.getResponseCode();
            if (code != 200) throw new IllegalStateException("HTTP " + code);
            InputStream in = c.getInputStream();
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            in.close();
            return parse(out.toString("UTF-8"));
        } finally {
            c.disconnect();
        }
    }

    /** Extracts tag, release page and the first .apk asset from a GitHub release JSON body. */
    public static Release parse(String json) {
        if (json == null) return null;
        Release r = new Release();
        r.tag = stringField(json, "tag_name");
        r.htmlUrl = stringField(json, "html_url");
        r.apkUrl = firstApkUrl(json);
        if (r.tag == null) return null;
        r.version = r.tag.startsWith("v") ? r.tag.substring(1) : r.tag;
        return r;
    }

    /** True when `latest` (e.g. "v1.1.0") is newer than `current` ("1.0.4"). */
    public static boolean isNewer(String latest, String current) {
        int[] a = versionParts(latest);
        int[] b = versionParts(current);
        if (a.length == 0) return false;
        int n = Math.max(a.length, b.length);
        for (int i = 0; i < n; i++) {
            int x = i < a.length ? a[i] : 0;
            int y = i < b.length ? b[i] : 0;
            if (x != y) return x > y;
        }
        return false;
    }

    static int[] versionParts(String v) {
        if (v == null) return new int[0];
        if (v.startsWith("v") || v.startsWith("V")) v = v.substring(1);
        String[] bits = v.split("[^0-9]+");
        int count = 0;
        for (String b : bits) if (!b.isEmpty()) count++;
        int[] out = new int[count];
        int i = 0;
        for (String b : bits) {
            if (b.isEmpty()) continue;
            try {
                out[i++] = Integer.parseInt(b);
            } catch (NumberFormatException e) {
                out[i++] = 0;
            }
        }
        return out;
    }

    // ---------------------------------------------------------------- tiny JSON helpers

    /** Value of a top-level-ish string field, first occurrence. */
    static String stringField(String json, String key) {
        int at = json.indexOf("\"" + key + "\"");
        if (at < 0) return null;
        int colon = json.indexOf(':', at);
        if (colon < 0) return null;
        return readString(json, colon + 1);
    }

    /** First browser_download_url that points at an .apk. */
    static String firstApkUrl(String json) {
        int from = 0;
        while (true) {
            int at = json.indexOf("\"browser_download_url\"", from);
            if (at < 0) return null;
            int colon = json.indexOf(':', at);
            if (colon < 0) return null;
            String url = readString(json, colon + 1);
            if (url != null && url.toLowerCase().endsWith(".apk")) return url;
            from = colon + 1;
        }
    }

    /** Reads a JSON string literal starting at or after `from`; handles the usual escapes. */
    static String readString(String json, int from) {
        int q = json.indexOf('"', from);
        if (q < 0) return null;
        StringBuilder sb = new StringBuilder();
        for (int i = q + 1; i < json.length(); i++) {
            char ch = json.charAt(i);
            if (ch == '"') return sb.toString();
            if (ch != '\\') {
                sb.append(ch);
                continue;
            }
            if (++i >= json.length()) break;
            char esc = json.charAt(i);
            switch (esc) {
                case 'n': sb.append('\n'); break;
                case 't': sb.append('\t'); break;
                case 'r': sb.append('\r'); break;
                case 'u':
                    if (i + 4 < json.length()) {
                        try {
                            sb.append((char) Integer.parseInt(json.substring(i + 1, i + 5), 16));
                            i += 4;
                        } catch (NumberFormatException ignored) { }
                    }
                    break;
                default: sb.append(esc);
            }
        }
        return null;
    }
}
