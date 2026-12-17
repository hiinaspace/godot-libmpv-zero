# Decode-only ffmpeg for the libmpv video runtime (V1 round, 2026-12-17).
#
# Prim plays co-watched media through libmpv: demux + decode + swscale/swresample + a few lavfi
# filters, over file/http(s)/hls/dash/rtsp/rtmp/tcp/udp (yt-dlp resolves page URLs to https media).
# It never encodes, records, or opens capture devices, so everything on the encode side goes.
#
# Kept on purpose:
#   decoders      all native ffmpeg decoders (h264, hevc, vp8, vp9, mpeg*, aac, mp3, vorbis, opus, ac3/eac3, flac,
#                 ass/srt/webvtt/pgs ...), plus dav1d for AV1 (the fast path; ffmpeg has no native av1 software decoder)
#   demuxers      all (mkv, mp4/mov, webm, avi, mpegts, hls, dash, flv, ogg ...), dash/xml2 for .mpd manifests
#   protocols     all native ones + gnutls (https, tls); ffmpeg's own http stack is what mpv uses once libcurl is off
#   hw decode     vulkan, vaapi (libva), nvdec/cuvid (dlopen, no library of ours): Prim pins hwdec=no today and
#                 LIBMPV_ZERO_HWDEC=vulkan|auto-safe is the experiment path, so the code stays; it costs about 1 MB
#   libavfilter   mpv's lavfi filters (--af/--vf, deinterlace, format) need it
#   encoders      png and mjpeg only (mpv screenshot command; a few KB)
{ pkgs }:
(pkgs.ffmpeg.override {
  ffmpegVariant = "headless";
  # encoders and codec-wrapper libraries (the native decoders cover vp8/vp9/theora/vorbis/opus/mp3/xvid/jpeg2000/webp)
  withX264 = false; withX265 = false; withSvtav1 = false; withAom = false; withVpx = false;
  withMp3lame = false; withOpus = false; withVorbis = false; withTheora = false; withXvid = false;
  withOpenjpeg = false; withWebp = false; withSpeex = false; withZvbi = false; withOpenapv = false;
  withVidStab = false; withNvenc = false; withAmf = false;
  # network/input extras Prim does not use (kept: gnutls for https, xml2 for dash)
  withSrt = false; withSsh = false; withRist = false; withGmp = false; withBluray = false;
  # filters/graphics/audio extras (mpv has its own libass, freetype, soxr-less swresample, zimg-less swscale)
  withAss = false; withFontconfig = false; withFreetype = false; withFribidi = false; withHarfbuzz = false;
  withOpencl = false; withZimg = false; withSoxr = false; withOpenmpt = false;
  # devices: capture/playback devices and v4l2 m2m hardware are not used
  withAlsa = false; withV4l2 = false;
  buildAvdevice = false; buildFfmpeg = false; buildFfprobe = false; buildFfplay = false;
}).overrideAttrs (old: {
  pname = "ffmpeg-slim";
  configureFlags = old.configureFlags ++ [
    "--disable-encoders" "--enable-encoder=png,mjpeg"
    "--disable-muxers"
    "--disable-indevs" "--disable-outdevs"
  ];
})
