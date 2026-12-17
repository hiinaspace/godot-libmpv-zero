#!/usr/bin/env python3
"""Decode matrix for the libmpv runtime: container x codec samples, generated with a FULL ffmpeg,
played with the runtime's mpv (vo=null, ao=null) and checked for real decoding.

  decode_matrix.py --ffmpeg FULL_FFMPEG_BIN --mpv MPV_BIN --work DIR [--json out.json] [--only SUBSTR]

The samples are 1.5 s long, 160x90, generated here (never stored). A case passes when mpv exits 0,
plays at least 80% of the clip (time-pos from a lua observer: so the lua runtime is exercised too),
reports the expected decoders, and logs no decoder or demuxer failure. Subtitle cases also need the
decoded text to arrive in `sub-text`. Network cases (http, https, hls and dash over loopback) serve
the generated files from this process.

Cases marked `dropped` use a library the slim runtime deliberately leaves out (speex, tracker music);
the run reports them as expected failures rather than failing, and fails if one starts passing without
the list being updated only in that the report says so (not an error).
Exit 0 when every non-dropped case passes.
"""
import argparse, http.server, json, os, re, shutil, socketserver, ssl, subprocess, sys, threading
from pathlib import Path

LUA = r"""
local utils = require 'mp.utils'
local maxpos, subtext, vcodec, acodec, w, rate = 0, "", "", "", 0, 0
mp.observe_property("time-pos", "number", function(_, v) if v and v > maxpos then maxpos = v end end)
mp.observe_property("sub-text", "string", function(_, v) if v and v ~= "" then subtext = v end end)
local function snap()
  vcodec = mp.get_property("video-format") or vcodec
  acodec = mp.get_property("audio-codec-name") or acodec
  w = mp.get_property_number("video-params/w") or w
  rate = mp.get_property_number("audio-params/samplerate") or rate
end
mp.register_event("playback-restart", snap)
mp.add_periodic_timer(0.2, snap)
mp.register_event("shutdown", function()
  snap()
  local d = mp.get_property_number("duration") or 0
  mp.msg.warn("PRIMCHECK " .. utils.format_json({maxpos = maxpos, duration = d, sub = subtext, v = vcodec, a = acodec, w = w, rate = rate}))
end)
"""

V = {  # name -> (ffmpeg video args, expected mpv decoder substring)
    "h264": (["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"], "h264"),
    "h264-10bit": (["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le"], "h264"),
    "hevc": (["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-x265-params", "log-level=none"], "hevc"),
    "hevc-10bit": (["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-x265-params", "log-level=none"], "hevc"),
    "vp8": (["-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8"], "vp8"),
    "vp9": (["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-pix_fmt", "yuv420p"], "vp9"),
    "vp9-10bit": (["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-pix_fmt", "yuv420p10le"], "vp9"),
    "av1": (["-c:v", "libsvtav1", "-preset", "12", "-pix_fmt", "yuv420p"], "av1"),
    "av1-10bit": (["-c:v", "libsvtav1", "-preset", "12", "-pix_fmt", "yuv420p10le"], "av1"),
    "av1-aom": (["-c:v", "libaom-av1", "-cpu-used", "8", "-crf", "40", "-b:v", "0", "-pix_fmt", "yuv420p"], "av1"),
    "mpeg4": (["-c:v", "mpeg4"], "mpeg4"),
    "mpeg2": (["-c:v", "mpeg2video"], "mpeg2"),
    "mpeg1": (["-c:v", "mpeg1video"], "mpeg1"),
    "theora": (["-c:v", "libtheora"], "theora"),
    "prores": (["-c:v", "prores_ks", "-profile:v", "0"], "prores"),
    "wmv2": (["-c:v", "wmv2"], "wmv2"),
    "mjpeg": (["-c:v", "mjpeg", "-pix_fmt", "yuvj420p"], "mjpeg"),
    "flv1": (["-c:v", "flv"], "flv"),
}
A = {  # name -> (ffmpeg audio args, expected decoder substring)
    "aac": (["-c:a", "aac"], "aac"),
    "opus": (["-c:a", "libopus"], "opus"),
    "vorbis": (["-c:a", "libvorbis"], "vorbis"),
    "mp3": (["-c:a", "libmp3lame"], "mp3"),
    "flac": (["-c:a", "flac"], "flac"),
    "ac3": (["-c:a", "ac3"], "ac3"),
    "eac3": (["-c:a", "eac3"], "eac3"),
    "dts": (["-c:a", "dca", "-strict", "-2"], "dts"),
    "alac": (["-c:a", "alac"], "alac"),
    "pcm": (["-c:a", "pcm_s16le"], "pcm"),
    "mp2": (["-c:a", "mp2"], "mp2"),
    "wmav2": (["-c:a", "wmav2"], "wmav2"),
    "speex": (["-c:a", "libspeex"], "speex"),
}

# (case name, container ext, video, audio, extra output args, dropped?)
CASES = [
    # mp4 / mov
    ("mp4 h264+aac", "mp4", "h264", "aac"), ("mp4 hevc+aac", "mp4", "hevc", "aac"),
    ("mp4 av1+opus", "mp4", "av1", "opus"), ("mp4 vp9+aac", "mp4", "vp9", "aac"),
    ("mp4 mpeg4+mp3", "mp4", "mpeg4", "mp3"), ("mp4 h264+ac3", "mp4", "h264", "ac3"),
    ("mp4 h264+eac3", "mp4", "h264", "eac3"), ("mp4 h264-10bit+aac", "mp4", "h264-10bit", "aac"),
    ("mp4 hevc-10bit+aac", "mp4", "hevc-10bit", "aac"), ("mp4 av1-10bit+aac", "mp4", "av1-10bit", "aac"),
    ("mov prores+pcm", "mov", "prores", "pcm"), ("mov h264+alac", "mov", "h264", "alac"),
    # matroska
    ("mkv h264+aac", "mkv", "h264", "aac"), ("mkv hevc+eac3", "mkv", "hevc", "eac3"),
    ("mkv vp8+vorbis", "mkv", "vp8", "vorbis"), ("mkv vp9+opus", "mkv", "vp9", "opus"),
    ("mkv av1+flac", "mkv", "av1", "flac"), ("mkv av1-aom+opus", "mkv", "av1-aom", "opus"),
    ("mkv h264+dts", "mkv", "h264", "dts"), ("mkv h264+ac3", "mkv", "h264", "ac3"),
    ("mkv mpeg2+mp2", "mkv", "mpeg2", "mp2"), ("mkv hevc-10bit+opus", "mkv", "hevc-10bit", "opus"),
    ("mkv vp9-10bit+opus", "mkv", "vp9-10bit", "opus"), ("mkv h264+mp3", "mkv", "h264", "mp3"),
    # webm
    ("webm vp8+vorbis", "webm", "vp8", "vorbis"), ("webm vp9+opus", "webm", "vp9", "opus"),
    ("webm av1+opus", "webm", "av1", "opus"),
    # avi, flv, ts, mpg, ogv, wmv
    ("avi mpeg4+mp3", "avi", "mpeg4", "mp3"), ("avi mpeg4+ac3", "avi", "mpeg4", "ac3"), ("avi mjpeg+pcm", "avi", "mjpeg", "pcm"),
    ("flv h264+aac", "flv", "h264", "aac"), ("flv flv1+mp3", "flv", "flv1", "mp3"),
    ("ts h264+aac", "ts", "h264", "aac"), ("ts hevc+ac3", "ts", "hevc", "ac3"), ("ts mpeg2+mp2", "ts", "mpeg2", "mp2"),
    ("mpg mpeg1+mp2", "mpg", "mpeg1", "mp2"),
    ("ogv theora+vorbis", "ogv", "theora", "vorbis"), ("wmv wmv2+wmav2", "wmv", "wmv2", "wmav2"),
    # audio only
    ("mp3 file", "mp3", None, "mp3"), ("flac file", "flac", None, "flac"), ("ogg vorbis", "ogg", None, "vorbis"),
    ("ogg opus", "opus", None, "opus"), ("m4a aac", "m4a", None, "aac"), ("m4a alac", "m4a", None, "alac"),
    ("wav pcm", "wav", None, "pcm"), ("ac3 file", "ac3", None, "ac3"), ("eac3 file", "eac3", None, "eac3"),
    ("dts file", "dts", None, "dts"), ("aac adts", "aac", None, "aac"), ("mka opus", "mka", None, "opus"),
    # dropped on purpose (their only decoder is a library the slim ffmpeg does not link)
    ("ogg speex [dropped]", "ogg", None, "speex", True),
]
SUB_CASES = [  # (name, ext, subtitle codec args, text)
    ("mkv h264+aac+srt", "mkv", ["-c:s", "srt"]), ("mkv h264+aac+ass", "mkv", ["-c:s", "ass"]),
    ("mkv h264+aac+webvtt", "mkv", ["-c:s", "webvtt"]), ("mp4 h264+aac+mov_text", "mp4", ["-c:s", "mov_text"]),
]
SRT = "1\n00:00:00,000 --> 00:00:02,000\nhello subtitle\n\n"


def run(cmd, **kw):
    return subprocess.run(cmd, text=True, capture_output=True, **kw)


def gen(ffmpeg, out, v, a, extra=()):
    cmd = [ffmpeg, "-y", "-loglevel", "error"]
    if v:
        cmd += ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25"]
    cmd += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
    cmd += ["-t", "1.5"]
    if v:
        cmd += V[v][0]
    cmd += A[a][0] + list(extra) + [str(out)]
    p = run(cmd)
    return p.returncode == 0 and Path(out).exists(), p.stderr.strip()[-300:]


BAD = re.compile(r"Could not open codec|Error while decoding|Failed to open|Unsupported|No decoder|Cannot find a decoder|"
                 r"Failed to initialize|Error decoding|Invalid data found|Failed to recognize file format|Unable to open|"
                 r"Exiting\.\.\. \(Errors", re.I)


def play(mpv, lua, target, extra=()):
    cmd = [mpv, "--no-config", "--vo=null", "--ao=null", "--msg-level=all=warn,lua=info,cplayer=info", "--hwdec=no",
           "--script=" + str(lua), "--tls-verify=no", *extra, str(target)]
    p = run(cmd, timeout=60)
    out = p.stdout + p.stderr
    m = re.search(r"PRIMCHECK (\{.*\})", out)
    info = json.loads(m.group(1)) if m else {}
    return p.returncode, info, out


def check(case, rc, info, out, v, a, sub=None):
    why = []
    if rc != 0:
        why.append(f"exit {rc}")
    if not info:
        why.append("no lua report")
    else:
        if info.get("duration", 0) and info["maxpos"] < 0.8 * min(info["duration"], 1.5):
            why.append(f"played only {info['maxpos']:.2f}s of {info['duration']:.2f}s")
        if v and (V[v][1] not in info.get("v", "").lower() or not info.get("w")):
            why.append(f"video decoder {info.get('v')!r} w={info.get('w')}")
        if a and A[a][1] not in info.get("a", "").lower():
            why.append(f"audio decoder {info.get('a')!r}")
        if sub and "hello" not in info.get("sub", ""):
            why.append(f"subtitle text {info.get('sub')!r}")
    bad = [l for l in out.splitlines() if BAD.search(l)]
    if bad:
        why.append("log: " + bad[0][:120])
    return why


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve(directory, tls=None):
    handler = lambda *a, **k: Quiet(*a, directory=str(directory), **k)
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*tls)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffmpeg", required=True)
    ap.add_argument("--mpv", required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--only", default="")
    ap.add_argument("--openssl", default="openssl")
    a = ap.parse_args()
    work = a.work
    work.mkdir(parents=True, exist_ok=True)
    lua = work / "check.lua"
    lua.write_text(LUA)
    results = []

    def record(name, why, dropped=False, note=""):
        results.append({"case": name, "ok": not why, "dropped": dropped, "why": why, "note": note})
        tag = "ok " if not why else ("drop" if dropped else "FAIL")
        print(f"{tag:5}{name}" + (f"  <- {'; '.join(why)}" if why else ""), flush=True)

    for case in CASES:
        name, ext, v, au = case[:4]
        dropped = len(case) > 4
        if a.only and a.only not in name:
            continue
        f = work / f"{re.sub('[^a-z0-9]+', '_', name)}.{ext}"
        ok, err = gen(a.ffmpeg, f, v, au)
        if not ok:
            record(name, [f"sample not generated: {err}"], dropped)
            continue
        rc, info, out = play(a.mpv, lua, f)
        record(name, check(name, rc, info, out, v, au), dropped)

    for name, ext, sargs in SUB_CASES:
        if a.only and a.only not in name:
            continue
        srt = work / "sub.srt"
        srt.write_text(SRT)
        f = work / f"{re.sub('[^a-z0-9]+', '_', name)}.{ext}"
        cmd = [a.ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25",
               "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-i", str(srt),
               "-map", "0:v", "-map", "1:a", "-map", "2:s", "-t", "1.5", *V["h264"][0], *A["aac"][0], *sargs, str(f)]
        p = run(cmd)
        if p.returncode != 0:
            record(name, [f"sample not generated: {p.stderr.strip()[-200:]}"])
            continue
        rc, info, out = play(a.mpv, lua, f, ["--sid=1"])
        record(name, check(name, rc, info, out, "h264", "aac", sub=True))
    # external subtitle files next to a video: srt and ass
    if not a.only or "external" in a.only:
        base = work / "mkv_h264_plain.mkv"
        gen(a.ffmpeg, base, "h264", "aac")
        for ext in ("srt", "ass"):
            sf = work / f"ext.{ext}"
            if ext == "srt":
                sf.write_text(SRT)
            else:
                sf.write_text("[Script Info]\nScriptType: v4.00+\nPlayResX: 160\nPlayResY: 90\n\n[V4+ Styles]\n"
                              "Format: Name, Fontname, Fontsize, PrimaryColour, Bold, Alignment, MarginV\nStyle: Default,Sans,20,&H00FFFFFF,0,2,10\n\n"
                              "[Events]\nFormat: Layer, Start, End, Style, Text\nDialogue: 0,0:00:00.00,0:00:02.00,Default,hello subtitle\n")
            rc, info, out = play(a.mpv, lua, base, [f"--sub-file={sf}"])
            record(f"external .{ext} subtitle", check("", rc, info, out, "h264", "aac", sub=True))

    # network paths over loopback: http, https (self-signed), hls, dash
    net = work / "net"
    net.mkdir(exist_ok=True)
    if not a.only or "net" in a.only:
        gen(a.ffmpeg, net / "movie.mp4", "h264", "aac", ["-movflags", "+faststart"])
        for kind, args, out in (
            ("hls", ["-f", "hls", "-hls_time", "1", "-hls_list_size", "0"], net / "hls.m3u8"),
            ("dash", ["-f", "dash", "-seg_duration", "1"], net / "dash.mpd"),
        ):
            p = run([a.ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25",
                     "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "1.5", *V["h264"][0], *A["aac"][0], *args, str(out)])
            if p.returncode != 0:
                record(f"{kind} segments", [f"not generated: {p.stderr.strip()[-200:]}"])
        srv, port = serve(net)
        for fname, v, au, label in (("movie.mp4", "h264", "aac", "http mp4"), ("hls.m3u8", "h264", "aac", "http hls"), ("dash.mpd", "h264", "aac", "http dash")):
            rc, info, out = play(a.mpv, lua, f"http://127.0.0.1:{port}/{fname}")
            record(label, check(label, rc, info, out, v, au))
        srv.shutdown()
        key, crt = net / "key.pem", net / "crt.pem"
        r = run([a.openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(crt), "-days", "2", "-subj", "/CN=localhost"])
        if r.returncode == 0:
            srv, port = serve(net, (str(crt), str(key)))
            for fname, label in (("movie.mp4", "https mp4"), ("hls.m3u8", "https hls")):
                rc, info, out = play(a.mpv, lua, f"https://127.0.0.1:{port}/{fname}")
                record(label, check(label, rc, info, out, "h264", "aac"))
            srv.shutdown()
        else:
            record("https", [f"no certificate: {r.stderr[-120:]}"])

    bad = [r for r in results if not r["ok"] and not r["dropped"]]
    passed = sum(r["ok"] for r in results)
    print(f"\n{passed}/{len(results)} passed; {len(bad)} unexpected failures; "
          f"{sum(1 for r in results if not r['ok'] and r['dropped'])} expected drops")
    if a.json:
        a.json.write_text(json.dumps(results, indent=1))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
