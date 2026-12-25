package com.yueju.music;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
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

/**
 * 乐聚 · 手机版
 * WebView 承载界面，原生负责两件事：
 * 1) 代发 HTTP（绕开网页跨域限制，自动带各平台 Referer）
 * 2) 播放交给 PlayService 前台服务，App 退到后台/锁屏后继续播
 */
public class MainActivity extends Activity {

    private WebView web;
    private final Handler ui = new Handler(Looper.getMainLooper());

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        getWindow().setFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON,
                WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        PlayService.bind(this);
        askNotification();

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

    /** Android 13+ 需要通知权限，否则后台播放没有通知栅控制 */
    private void askNotification() {
        if (Build.VERSION.SDK_INT >= 33) {
            try {
                if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                        != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 9);
                }
            } catch (Exception ignored) { }
        }
    }

    /** 供 PlayService 回调网页面板（进度、播放状态、自动下一首） */
    public void runJs(final String code) {
        ui.post(new Runnable() {
            public void run() {
                if (web != null) {
                    try { web.evaluateJavascript(code, null); } catch (Exception ignored) { }
                }
            }
        });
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

        /** 播放直链：交给 PlayService，退后台/锁屏继续放（曲名从页面里取，供通知栅显示） */
        @JavascriptInterface
        public void playUrl(final String url, final String cbId) {
            final Intent i = new Intent(PlayService.ACT_URL);
            i.putExtra("url", url);
            i.putExtra("title", "乐聚");
            i.putExtra("artist", "在线音乐");
            ui.post(new Runnable() {
                public void run() {
                    if (web == null) { PlayService.run(MainActivity.this, i); return; }
                    web.evaluateJavascript(
                            "(function(){try{var s=songs[idx];return (s&&s.title)?s.title:'';}catch(e){return '';}})()",
                            new android.webkit.ValueCallback<String>() {
                                public void onReceiveValue(String v) {
                                    String t = unquote(v);
                                    if (t != null && t.length() > 0) i.putExtra("title", t);
                                    web.evaluateJavascript(
                                            "(function(){try{var s=songs[idx];return (s&&s.artist)?s.artist:'';}catch(e){return '';}})()",
                                            new android.webkit.ValueCallback<String>() {
                                                public void onReceiveValue(String v2) {
                                                    String ar = unquote(v2);
                                                    if (ar != null && ar.length() > 0) i.putExtra("artist", ar);
                                                    PlayService.run(MainActivity.this, i);
                                                }
                                            });
                                }
                            });
                }
            });
        }

        /** evaluateJavascript 返回的是带引号的 JSON 字符串，这里去掉引号 */
        private String unquote(String v) {
            if (v == null) return "";
            if (v.equals("null")) return "";
            if (v.length() > 1 && v.charAt(0) == '"' && v.charAt(v.length() - 1) == '"') {
                v = v.substring(1, v.length() - 1);
            }
            return v.replace("\\\"", "\"").replace("\\\\", "\\");
        }

        @JavascriptInterface
        public void pause() {
            PlayService.run(MainActivity.this, new Intent(PlayService.ACT_PAUSE));
        }

        @JavascriptInterface
        public void resume() {
            PlayService.run(MainActivity.this, new Intent(PlayService.ACT_RESUME));
        }

        @JavascriptInterface
        public void stop() {
            PlayService.run(MainActivity.this, new Intent(PlayService.ACT_STOP));
        }

        @JavascriptInterface
        public void seekTo(int ms) {
            Intent i = new Intent(PlayService.ACT_SEEK);
            i.putExtra("ms", ms);
            PlayService.run(MainActivity.this, i);
        }

        @JavascriptInterface
        public void setVolume(float v) {
            Intent i = new Intent(PlayService.ACT_VOL);
            i.putExtra("v", v);
            PlayService.run(MainActivity.this, i);
        }

        @JavascriptInterface
        public String version() { return "1.1"; }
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

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        PlayService.unbind(this);
        super.onDestroy();
    }
}
