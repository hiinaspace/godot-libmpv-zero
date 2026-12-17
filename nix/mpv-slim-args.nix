# mpv-unwrapped feature switches for the libmpv-zero runtime (V1 round, 2026-12-17).
# The Godot extension drives libmpv with vo=libmpv (Vulkan handoff) and ao=godot: no windowing, no audio
# backend, no DRM/disc/CD input. What stays: libass subtitles, lua (ytdl_hook for yt-dlp page URLs and
# the built-in scripts), libplacebo/shaderc, ffmpeg's own http/tls stack.
{
  alsaSupport = false; pulseSupport = false; pipewireSupport = false; openalSupport = false;
  jackaudioSupport = false; sdl2Support = false;
  x11Support = false; waylandSupport = false; vaapiSupport = false; vdpauSupport = false; drmSupport = false;
  archiveSupport = false; bluraySupport = false; cacaSupport = false; cddaSupport = false; dvdnavSupport = false;
  dvbinSupport = false; sixelSupport = false; vapoursynthSupport = false;
  curlSupport = false;      # ffmpeg's http/https does the same job; one TLS stack instead of two
  javascriptSupport = false; # ytdl_hook and the built-in scripts are lua
  rubberbandSupport = false; # only for --af=rubberband; speed changes use scaletempo2
  cmsSupport = false;       # lcms2: ICC profile option only
}
