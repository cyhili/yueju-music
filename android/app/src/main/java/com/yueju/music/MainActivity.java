package com.yueju.music;

import android.app.Activity;
import android.content.Context;
import android.graphics.Color;
import android.media.AudioAttributes;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.HashMap;
import java.util.Map;

/**
 * 乐聚 · 手机版
 * WebView 承载界面，原生负责两件事：
 * 1) 代发 HTTP（绕开网页跨域限制，自动带各平台 Referer）
 * 2) MediaPlayer 播放（可带防盗链请求头，支持进度/暂停/seek）
 */
public class MainActivity extends Activity {

    private WebView web;
    private MediaPlayer player;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final Handler tick = new Handler(Looper.getMainLooper());
    private boolean seekingFromNative = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        getWindow().setFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON,
                WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#0b0d12"));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setTextZoom(100);
        web.setWebViewClient(new WebViewClient());
        web.setWebChromeClient(new WebChromeClient());
        web.addJavascriptInterface(new Bridge(), "MusicNative");
        web.loadUrl("file:///android_asset/index.html");

        setContentView(web, new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    // ------------------------------------------------------------- JS 桥
    public class Bridge {

        /** 代发 GET，回调 window.__onData(id, ok, body) */
        @JavascriptInterface
        public void httpGet(final String url, final String cbId) {
            new Thread(new Runnable() {
                public void run() {
                    String body = "";
                    boolean ok = true;
                    HttpURLConnection c = null;
                    try {
                        c = (HttpURLConnection) new URL(url).openConnection();
                        c.setConnectTimeout(12000);
                        c.setReadTimeout(15000);
                        c.setInstanceFollowRedirects(true);
                        c.setRequestProperty("User-Agent", UA);
                        c.setRequestProperty("Accept", "*/*");
                        String ref = refererFor(url);
                        if (ref != null) c.setRequestProperty("Referer", ref);
                        int code = c.getResponseCode();
                        InputStream in = code >= 400 ? c.getErrorStream() : c.getInputStream();
                        body = readAll(in);
                        if (code >= 400) { ok = false; body = "HTTP " + code + " " + body; }
                    } catch (Exception e) {
                        ok = false;
                        body = String.valueOf(e.getMessage());
                    } finally {
                        if (c != null) c.disconnect();
                    }
                    final String b = body;
                    final boolean o = ok;
                    ui.post(new Runnable() {
                        public void run() {
                            js("window.__onData('" + cbId + "'," + o + "," + JSONObject.quote(b) + ")");
                        }
                    });
                }
            }).start();
        }

        /** 播放直链，回调 window.__onPlay(ok, msg) */
        @JavascriptInterface
        public void playUrl(final String url, final String cbId) {
            new Thread(new Runnable() {
                public void run() {
                    String err = null;
                    try {
                        release();
                        final MediaPlayer p = new MediaPlayer();
                        p.setAudioAttributes(new AudioAttributes.Builder()
                                .setUsage(AudioAttributes.USAGE_MEDIA)
                                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                                .build());
                        p.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                            public void onPrepared(MediaPlayer mp) {
                                mp.start();
                                startTick();
                                js("window.__onPlay(true,'')");
                            }
                        });
                        p.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                            public void onCompletion(MediaPlayer mp) {
                                js("window.__onEnd()");
                            }
                        });
                        p.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                            public boolean onError(MediaPlayer mp, int what, int extra) {
                                js("window.__onPlay(false,'播放器错误 " + what + "/" + extra + "')");
                                return true;
                            }
                        });
                        Map<String, String> h = new HashMap<String, String>();
                        String ref = refererFor(url);
                        if (ref != null) h.put("Referer", ref);
                        h.put("User-Agent", UA);
                        if (Build.VERSION.SDK_INT >= 14) {
                            p.setDataSource(MainActivity.this, android.net.Uri.parse(url), h);
                        } else {
                            p.setDataSource(url);
                        }
                        player = p;
                        p.prepareAsync();
                    } catch (Exception e) {
                        err = String.valueOf(e.getMessage());
                    }
                    if (err != null) {
                        final String m = err;
                        ui.post(new Runnable() {
                            public void run() {
                                js("window.__onPlay(false," + JSONObject.quote(m) + ")");
                            }
                        });
                    }
                }
            }).start();
        }

        @JavascriptInterface
        public void pause() { ui.post(new Runnable() { public void run() {
            if (player != null && player.isPlaying()) player.pause(); } }); }

        @JavascriptInterface
        public void resume() { ui.post(new Runnable() { public void run() {
            if (player != null && !player.isPlaying()) player.start(); } }); }

        @JavascriptInterface
        public void stop() { ui.post(new Runnable() { public void run() { release(); } }); }

        @JavascriptInterface
        public void seekTo(final int ms) { ui.post(new Runnable() { public void run() {
            if (player != null) player.seekTo(ms); } }); }

        @JavascriptInterface
        public void setVolume(final float v) { ui.post(new Runnable() { public void run() {
            if (player != null) player.setVolume(v, v); } }); }

        @JavascriptInterface
        public String version() { return "1.0"; }
    }

    // ------------------------------------------------------------- 内部工具
    private static final String UA =
            "Mozilla/5.0 (Linux; Android 13; Pixel 6) AppleWebKit/537.36 "
                    + "(KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36";

    private static String refererFor(String url) {
        if (url.contains("kuwo.cn")) return "https://www.kuwo.cn/";
        if (url.contains("126.net") || url.contains("music.163.com")) return "https://music.163.com/";
        if (url.contains("kugou.com")) return "https://www.kugou.com/";
        return null;
    }

    private static String readAll(InputStream in) throws Exception {
        if (in == null) return "";
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
        in.close();
        return new String(bos.toByteArray(), "UTF-8");
    }

    private void js(final String code) {
        if (web != null) web.evaluateJavascript(code, null);
    }

    private void startTick() {
        tick.removeCallbacksAndMessages(null);
        tick.postDelayed(new Runnable() {
            public void run() {
                if (player != null) {
                    try {
                        int pos = player.getCurrentPosition();
                        int dur = player.getDuration();
                        js("window.__onPos(" + pos + "," + dur + ","
                                + (player.isPlaying() ? "true" : "false") + ")");
                    } catch (Exception ignored) { }
                    tick.postDelayed(this, 500);
                }
            }
        }, 500);
    }

    private void release() {
        tick.removeCallbacksAndMessages(null);
        if (player != null) {
            try { player.stop(); } catch (Exception ignored) { }
            try { player.release(); } catch (Exception ignored) { }
            player = null;
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (player != null && player.isPlaying()) player.pause();
    }

    @Override
    protected void onDestroy() {
        release();
        super.onDestroy();
    }
}
