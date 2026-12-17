{
  description = "Linux development environment for the Godot libmpv Vulkan player";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/dc5d91f840324650bac8c379428c7037a416959a";
    # Newer nixpkgs, used ONLY for its mpv 0.42 and libplacebo 7.387 package
    # recipes; they are built with the pinned nixpkgs toolchain above so the
    # libmpv matches the glibc of the patched Godot.
    nixpkgs-mpv = {
      url = "github:NixOS/nixpkgs/04906337b6d53e8bb0eaf0470ae9f070a4d4eb55";
      flake = false;
    };
    mpv-src = {
      url = "github:hiinaspace/mpv/5f4d6211187375568c273262eacb44304ea618b1";
      flake = false;
    };
  };

  outputs = { self, nixpkgs, nixpkgs-mpv, mpv-src }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };
      godot = import ./nix/godot-official.nix { inherit pkgs; };
      steam-audio = import ./nix/steam-audio.nix { inherit pkgs; };
      godot-interop = pkgs.godot_4.overrideAttrs (old: {
        patches = (old.patches or [ ]) ++ [
          ./patches/godot/0001-enable-libplacebo-device-features.patch
          ./patches/godot/0002-retire-audio-before-extension-unload.patch
          ./patches/godot/0003-track-external-texture-writes.patch
        ];
        sconsFlags = old.sconsFlags ++ [ "use_static_cpp=false" ];
      });
      libplacebo-base = pkgs.callPackage
        (nixpkgs-mpv + "/pkgs/by-name/li/libplacebo/package.nix") { };
      libplacebo = libplacebo-base.overrideAttrs (old: {
        patches = (old.patches or [ ]) ++ [
          ./patches/libplacebo/0001-lower-empty-synchronization-scopes.patch
        ];
      });
      # Decode-only ffmpeg (V1, 2026-12): what Prim's co-watch path plays is demuxed and decoded,
      # never encoded. See nix/ffmpeg-slim.nix for what is kept and why.
      ffmpeg-slim = import ./nix/ffmpeg-slim.nix { inherit pkgs; };
      # libass's text shaper without glib. harfbuzz only uses glib for its optional GLib/GObject glue, which
      # libass does not call; with it, the runtime shipped libglib (1.5 MB, plus pcre2 and libffi) whose
      # glibc 2.43 `free_sized`/`free_aligned_sized` calls do not resolve on Ubuntu 24.04 (V2 round).
      harfbuzz-noglib = pkgs.harfbuzz.overrideAttrs (old: {
        outputs = builtins.filter (o: o != "devdoc") old.outputs; # -Ddocs=disabled leaves it empty
        buildInputs = builtins.filter (d: !(pkgs.lib.hasPrefix "glib" (d.pname or d.name or ""))) (old.buildInputs or [ ]);
        mesonFlags = (old.mesonFlags or [ ]) ++ [ "-Dglib=disabled" "-Dgobject=disabled" "-Dintrospection=disabled" "-Ddocs=disabled" ];
        nativeBuildInputs = builtins.filter (d: !(pkgs.lib.hasPrefix "gobject-introspection" (d.pname or d.name or "")) && !(pkgs.lib.hasPrefix "gtk-doc" (d.pname or d.name or ""))) (old.nativeBuildInputs or [ ]);
      });
      # libass picks FcConfigSetDefaultSubstitute (fontconfig 2.17, 2025) at compile time when the headers are new
      # enough, so a host with an older libfontconfig (Ubuntu 24.04 has 2.15) fails to load libass with
      # `undefined symbol: FcConfigSetDefaultSubstitute`. FcDefaultSubstitute does the same on every version. (Quiet: the pin CI uses has an older libass without the call; the portable package gate checks the result.)
      libass-noglib = (pkgs.libass.override { harfbuzz = harfbuzz-noglib; }).overrideAttrs (old: {
        postPatch = (old.postPatch or "") + ''
          substituteInPlace libass/ass_fontconfig.c --replace-quiet "FC_VERSION >= 21700" "0"
        '';
      });
      mpv-base-for = args: pkgs.callPackage
        (nixpkgs-mpv + "/pkgs/by-name/mp/mpv-unwrapped/package.nix") ({ inherit libplacebo; } // args);
      mkMpv = base: base.overrideAttrs (old: {
        pname = "libmpv-godot";
        version = "0.42.0-godot-5f4d6211";
        src = mpv-src;
        patches = (old.patches or [ ]) ++ [
          ./patches/mpv/0001-finish-vulkan-handoff-before-return.patch
          ./patches/mpv/0002-drive-audio-from-consumer-queue.patch
          ./patches/mpv/0003-return-images-in-the-handoff-layout.patch
          ./patches/mpv/0004-require-the-device-owners-enabled-features.patch
        ];
        doInstallCheck = false; # The fork reports its upstream version.
        postInstall = old.postInstall + ''
          cp ../include/mpv/godot_audio.h ../include/mpv/render_vk.h "$dev/include/mpv/"
        '';
      });
      mpv = mkMpv (mpv-base-for ({ ffmpeg = ffmpeg-slim; libass = libass-noglib; } // import ./nix/mpv-slim-args.nix));
      # The runtime as it was before the slim-down (nixpkgs' ffmpeg, every mpv feature): the baseline
      # the decode matrix and the size numbers are compared against. Not shipped.
      mpv-full = mkMpv (mpv-base-for { });
      decode-matrix = m: pkgs.runCommand "decode-matrix" {
        nativeBuildInputs = [ pkgs.python3 pkgs.openssl ];
      } ''
        mkdir -p $out
        python3 -I ${./tools/decode_matrix.py} --ffmpeg ${pkgs.ffmpeg-full}/bin/ffmpeg --mpv ${m}/bin/mpv \
          --work $TMPDIR/work --json $out/matrix.json | tee $out/matrix.txt
      '';
    in {
      packages.${system} = { inherit mpv mpv-full godot godot-interop steam-audio ffmpeg-slim; };
      # `nix build .#checks.x86_64-linux.decode-matrix`: container x codec samples made with ffmpeg-full, played by this mpv
      checks.${system} = { decode-matrix = decode-matrix mpv; decode-matrix-full = decode-matrix mpv-full; };
      devShells.${system}.default = pkgs.mkShell {
        packages = with pkgs; [
          cmake ninja pkg-config python3 scons patchelf binutils gdb
          vulkan-headers vulkan-loader vulkan-tools vulkan-validation-layers
          ffmpeg yt-dlp deno libpulseaudio
        ] ++ [ godot-interop ];
        buildInputs = [ mpv pkgs.stdenv.cc.cc.lib ];
        MPV_DIR = "${mpv.dev}";
        LIBMPV_ZERO_MPV_LIBRARY = "${mpv}/lib/libmpv.so.2";
        LIBMPV_ZERO_VULKAN_LIBRARY = "${pkgs.vulkan-loader}/lib/libvulkan.so.1";
        LIBMPV_ZERO_YTDLP = "${pkgs.yt-dlp}/bin/yt-dlp";
        # For prebuilt Steam Audio libraries; native Nix-built dependencies use RPATH.
        LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib ];
      };
    };
}
