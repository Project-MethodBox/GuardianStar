"""Start the Raspberry Pi's foreground device service."""

from .runtime import HERE, VOICE_CONFIG, EdgeServer, Runtime, read


def main():
    local = HERE / "local.toml"
    voice_local = VOICE_CONFIG / "local.toml"
    runtime = Runtime(read(HERE / "settings.toml"), read(local) if local.is_file() else {},
                      read(VOICE_CONFIG / "settings.toml"), read(voice_local) if voice_local.is_file() else {})
    try:
        with EdgeServer(runtime) as server:
            runtime.start()
            print(f"GuardianStar 已启动，设备接入端口 {server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
