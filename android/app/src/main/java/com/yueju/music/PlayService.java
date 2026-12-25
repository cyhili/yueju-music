package com.yueju.music;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.media.AudioAttributes;
import android.media.MediaPlayer;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;

import org.json.JSONObject;

import java.lang.ref.WeakReference;
import java.util.HashMap;
import java.util.Map;

/**
 * 前台播放服务：让音乐在 App 退到后台、锁屏后继续播放。
 * - 前台服务 + 常驻通知（播放/暂停、上一首、下一首、停止）
 * - MediaSession：锁屏和蓝牙/耳机按键可控制
 * - PARTIAL_WAKE_LOCK：息屏后 CPU 不被挂起
 */
public class PlayService extends Service {

    public static final String ACT_URL   = "yueju.act.url";
    public static final String ACT_PAUSE = "yueju.act.pause";
    public static final String ACT_RESUME = "yueju.act.resume";
    public static final String ACT_TOGGLE = "yueju.act.toggle";
    public static final String ACT_STOP  = "yueju.act.stop";
    public static final String ACT_SEEK  = "yueju.act.seek";
    public static final String ACT_VOL   = "yueju.act.vol";
    public static final String ACT_PREV  = "yueju.act.prev";
    public static final String ACT_NEXT  = "yueju.act.next";

    private static final String CHAN = "yueju_play";
    private static final int NOTI_ID = 101;
    private static final String UA =
            "Mozilla/5.0 (Linux; Android 13; Pixel 6) AppleWebKit/537.36 "
                    + "(KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36";

    private static PlayService I;
    private static WeakReference<MainActivity> hostRef = new WeakReference<MainActivity>(null);

    private MediaPlayer mp;
    private MediaSession session;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final Handler ticker = new Handler(Looper.getMainLooper());
    private String title = "乐聚";
    private String artist = "在线音乐";
    private boolean foreground = false;

    /* ------------------------------------------------ 对外静态入口 */
    public static void bind(MainActivity a) { hostRef = new WeakReference<MainActivity>(a); }

    public static void unbind(MainActivity a) {
        if (hostRef.get() == a) hostRef = new WeakReference<MainActivity>(null);
    }

    public static PlayService get() { return I; }

    /** 给服务发命令（服务没起来会自动拉起） */
    public static void run(Context c, Intent i) {
        i.setClass(c, PlayService.class);
        if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(i);
        else c.startService(i);
    }

    /* ------------------------------------------------ 生命周期 */
    @Override
    public void onCreate() {
        super.onCreate();
        I = this;
        createChannel();

        session = new MediaSession(this, "YueJu");
        session.setFlags(MediaSession.FLAG_HANDLES_MEDIA_BUTTONS
                | MediaSession.FLAG_HANDLES_TRANSPORT_CONTROLS);
        session.setCallback(new MediaSession.Callback() {
            @Override public void onPlay() { doResume(); }
            @Override public void onPause() { doPause(); }
            @Override public void onStop() { doStop(); }
            @Override public void onSkipToNext() { extNext(); }
            @Override public void onSkipToPrevious() { extPrev(); }
        });
        session.setActive(true);
        goForeground();
    }

    @Override
    public int onStartCommand(Intent it, int flags, int startId) {
        if (it != null && it.getAction() != null) {
            String a = it.getAction();
            if (ACT_URL.equals(a)) {
                String t = it.getStringExtra("title");
                String ar = it.getStringExtra("artist");
                if (t != null && t.length() > 0) title = t;
                if (ar != null) artist = ar;
                playUrl(it.getStringExtra("url"));
            } else if (ACT_PAUSE.equals(a)) {
                doPause();
            } else if (ACT_RESUME.equals(a)) {
                doResume();
            } else if (ACT_TOGGLE.equals(a)) {
                if (mp != null && isPlaying()) doPause(); else doResume();
            } else if (ACT_STOP.equals(a)) {
                doStop();
            } else if (ACT_SEEK.equals(a)) {
                seek(it.getIntExtra("ms", 0));
            } else if (ACT_VOL.equals(a)) {
                setVolume(it.getFloatExtra("v", 1f));
            } else if (ACT_PREV.equals(a)) {
                extPrev();
            } else if (ACT_NEXT.equals(a)) {
                extNext();
            }
        }
        goForeground();
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }

    @Override
    public void onDestroy() {
        release();
        if (session != null) {
            session.setActive(false);
            session.release();
            session = null;
        }
        I = null;
        super.onDestroy();
    }

    /* ------------------------------------------------ 播放控制 */
    private boolean isPlaying() {
        try { return mp != null && mp.isPlaying(); } catch (Exception e) { return false; }
    }

    private void playUrl(final String url) {
        ui.post(new Runnable() {
            public void run() {
                release();
                if (url == null) { js("window.__onPlay&&window.__onPlay(false,'没有可用的音频地址')"); return; }
                try {
                    MediaPlayer p = new MediaPlayer();
                    p.setAudioAttributes(new AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_MEDIA)
                            .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                            .build());
                    // 息屏继续播放的关键：拿住 PARTIAL_WAKE_LOCK
                    p.setWakeMode(PlayService.this, PowerManager.PARTIAL_WAKE_LOCK);
                    p.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                        public void onPrepared(MediaPlayer m) {
                            try { m.start(); } catch (Exception ignored) { }
                            updateSession(true);
                            goForeground();
                            startTick();
                            js("window.__onPlay&&window.__onPlay(true,'')");
                        }
                    });
                    p.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                        public void onCompletion(MediaPlayer m) {
                            updateSession(false);
                            goForeground();
                            js("window.__onEnd&&window.__onEnd()");
                        }
                    });
                    p.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                        public boolean onError(MediaPlayer m, int what, int extra) {
                            js("window.__onPlay&&window.__onPlay(false," +
                                    JSONObject.quote("播放器错误 " + what + "/" + extra) + ")");
                            return true;
                        }
                    });
                    Map<String, String> h = new HashMap<String, String>();
                    String ref = refererFor(url);
                    if (ref != null) h.put("Referer", ref);
                    h.put("User-Agent", UA);
                    p.setDataSource(PlayService.this, Uri.parse(url), h);
                    mp = p;
                    p.prepareAsync();
                } catch (Exception e) {
                    js("window.__onPlay&&window.__onPlay(false," +
                            JSONObject.quote(String.valueOf(e.getMessage())) + ")");
                }
            }
        });
    }

    private void doPause() {
        ui.post(new Runnable() {
            public void run() {
                try { if (mp != null && mp.isPlaying()) mp.pause(); } catch (Exception ignored) { }
                updateSession(false);
                goForeground();
            }
        });
    }

    private void doResume() {
        ui.post(new Runnable() {
            public void run() {
                try { if (mp != null && !mp.isPlaying()) { mp.start(); startTick(); } } catch (Exception ignored) { }
                updateSession(true);
                goForeground();
            }
        });
    }

    private void doStop() {
        ui.post(new Runnable() {
            public void run() {
                release();
                if (session != null) {
                    session.setPlaybackState(new PlaybackState.Builder()
                            .setState(PlaybackState.STATE_STOPPED, -1, 1f).build());
                }
                stopForeground(true);
                foreground = false;
                stopSelf();
            }
        });
    }

    private void seek(final int ms) {
        ui.post(new Runnable() {
            public void run() { try { if (mp != null) mp.seekTo(ms); } catch (Exception ignored) { } }
        });
    }

    private void setVolume(final float v) {
        ui.post(new Runnable() {
            public void run() { try { if (mp != null) mp.setVolume(v, v); } catch (Exception ignored) { } }
        });
    }

    private void release() {
        ticker.removeCallbacksAndMessages(null);
        if (mp != null) {
            try { if (mp.isPlaying()) mp.stop(); } catch (Exception ignored) { }
            try { mp.release(); } catch (Exception ignored) { }
            mp = null;
        }
    }

    /* ------------------------------------------------ 进度回传 JS */
    private void startTick() {
        ticker.removeCallbacksAndMessages(null);
        ticker.postDelayed(new Runnable() {
            public void run() {
                if (mp != null) {
                    try {
                        js("window.__onPos&&window.__onPos(" + mp.getCurrentPosition() + ","
                                + mp.getDuration() + "," + (mp.isPlaying() ? "true" : "false") + ")");
                    } catch (Exception ignored) { }
                    ticker.postDelayed(this, 800);
                }
            }
        }, 600);
    }

    private void js(final String code) {
        MainActivity a = hostRef.get();
        if (a != null) a.runJs(code);
    }

    /** 让网页里的上一首 / 下一首逻辑继续接管（next/prev 是页面里的全局函数） */
    private void extNext() { js("if(window.next)window.next(false)"); }

    private void extPrev() { js("if(window.prev)window.prev()"); }

    /* ------------------------------------------------ 通知 / 前台服务 */
    private void createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) {
                NotificationChannel ch = new NotificationChannel(CHAN, "播放控制",
                        NotificationManager.IMPORTANCE_LOW);
                ch.setShowBadge(false);
                ch.setSound(null, null);
                nm.createNotificationChannel(ch);
            }
        }
    }

    private PendingIntent pi(String action, int req) {
        Intent i = new Intent(this, PlayService.class);
        if (action != null) i.setAction(action);
        int f = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) f |= PendingIntent.FLAG_IMMUTABLE;
        return PendingIntent.getService(this, req, i, f);
    }

    private Notification buildNotification() {
        Intent open = new Intent(this, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int f = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) f |= PendingIntent.FLAG_IMMUTABLE;
        PendingIntent openPi = PendingIntent.getActivity(this, 0, open, f);

        boolean playing = isPlaying();
        Notification.Builder b = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CHAN)
                : new Notification.Builder(this);
        b.setSmallIcon(R.drawable.ic_launcher)
                .setContentTitle(title)
                .setContentText(artist == null || artist.length() == 0 ? "乐聚 · 在线音乐" : artist)
                .setContentIntent(openPi)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(false)
                .addAction(android.R.drawable.ic_media_previous, "上一首", pi(ACT_PREV, 1))
                .addAction(playing ? android.R.drawable.ic_media_pause : android.R.drawable.ic_media_play,
                        playing ? "暂停" : "播放", pi(ACT_TOGGLE, 2))
                .addAction(android.R.drawable.ic_media_next, "下一首", pi(ACT_NEXT, 3))
                .addAction(android.R.drawable.ic_menu_close_clear_cancel, "停止", pi(ACT_STOP, 4));
        if (Build.VERSION.SDK_INT >= 21 && session != null) {
            Notification.MediaStyle st = new Notification.MediaStyle();
            st.setMediaSession(session.getSessionToken());
            st.setShowActionsInCompactView(0, 1, 2);
            b.setStyle(st);
        }
        return b.build();
    }

    private void goForeground() {
        Notification n = buildNotification();
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTI_ID, n, 0x00000002 /* FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK */);
        } else {
            startForeground(NOTI_ID, n);
        }
        foreground = true;
        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null) nm.notify(NOTI_ID, n);
    }

    private void updateSession(boolean playing) {
        if (session == null) return;
        PlaybackState st = new PlaybackState.Builder()
                .setActions(PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE
                        | PlaybackState.ACTION_PLAY_PAUSE | PlaybackState.ACTION_STOP
                        | PlaybackState.ACTION_SKIP_TO_NEXT | PlaybackState.ACTION_SKIP_TO_PREVIOUS)
                .setState(playing ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED,
                        mp != null ? mp.getCurrentPosition() : 0, 1f)
                .build();
        session.setPlaybackState(st);
    }

    private static String refererFor(String url) {
        if (url.contains("kuwo.cn")) return "https://www.kuwo.cn/";
        if (url.contains("126.net") || url.contains("music.163.com")) return "https://music.163.com/";
        if (url.contains("kugou.com")) return "https://www.kugou.com/";
        return null;
    }
}
