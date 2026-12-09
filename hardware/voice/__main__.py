"""Run one voice command on the Raspberry Pi."""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
import tomllib
import wave

from ..microphone import DEFAULT_CONFIG, MicrophoneConfig, MicrophoneError
from .deepseek import DeepSeek, DeepSeekError
from .intent_router import IntentRouter, RoutingError, load_applications, publish_call
from .speech import NoSpeechError, SpeechError, audio_from_file, audio_from_microphone

HERE = Path(__file__).resolve().parent


def read_toml(path: Path) -> dict:
    with path.open("rb") as source:
        return tomllib.load(source)


def print_json(value: dict) -> None:
    print(json.dumps(value, ensure_ascii=False))


def run(args: argparse.Namespace) -> None:
    settings = read_toml(HERE / "settings.toml")
    local_file = HERE / "local.toml"
    local = read_toml(local_file) if local_file.is_file() else {}
    api = settings["deepseek"]
    client = DeepSeek(
        os.environ.get("DEEPSEEK_API_KEY") or local.get("deepseek", {}).get("api_key", ""),
        api["model"],
        api["timeout_seconds"],
    )

    def listen() -> str:
        speech = settings["speech"]
        mode = speech["vad_mode"]
        wait = speech["wait_seconds"]
        limit = speech["max_utterance_seconds"]
        if type(mode) is not int or not 0 <= mode <= 3:
            raise ValueError("vad_mode 必须是 0 到 3 的整数")
        if type(wait) is not int or wait < 1 or type(limit) is not int or not 1 <= limit <= 120:
            raise ValueError("等待时间须为正整数，单段语音可配置为 1 至 120 秒")
        mic = MicrophoneConfig.load(args.mic_config)
        print("请说话", file=sys.stderr, flush=True)
        return client.transcribe(audio_from_microphone(mic, mode, wait, limit))

    mic_input = args.text is None and args.wav is None
    if args.text is not None:
        text = args.text.strip()
    elif args.wav is not None:
        text = client.transcribe(audio_from_file(args.wav))
    else:
        text = listen()
    if not text:
        raise SpeechError("未获得有效转写文本")
    if args.transcribe_only:
        print_json({"text": text})
        return

    router = IntentRouter(load_applications(args.apps), api["minimum_score"])
    app_input = {"original": text}
    prediction = client.classify(router.system_prompt, app_input)
    decision = router.interpret(prediction, text)
    if decision.status == "clarify" and mic_input:
        print(decision.question, file=sys.stderr, flush=True)
        try:
            answer = listen()
        except NoSpeechError:
            answer = ""
        if answer:
            app_input.update(question=decision.question, answer=answer)
            prediction = client.classify(router.system_prompt, app_input)
            decision = router.interpret(prediction, f"{text}\n{answer}")

    if decision.call is None:
        result = {"status": decision.status, "score": decision.score}
        if decision.question:
            result["question"] = decision.question
        print_json(result)
        return

    call = decision.call
    queue = router.queue_for(call)
    if not args.dry_run:
        bus = settings["rabbitmq"]
        url = (
            os.environ.get("GUARDIANSTAR_AMQP_URL")
            or local.get("rabbitmq", {}).get("url")
            or bus["url"]
        )
        publish_call(url, bus["exchange"], queue, call)
    print_json({
        "status": decision.status, "score": decision.score, "queue": queue,
        "published": not args.dry_run, "call": asdict(call),
    })


def main() -> int:
    parser = argparse.ArgumentParser(description="守护星端侧语音转写与意图转发")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--wav", type=Path, help="转写已有 PCM WAV，再识别意图")
    inputs.add_argument("--text", help="直接用文本联调意图识别")
    parser.add_argument("--dry-run", action="store_true", help="显示路由结果，不投递 RabbitMQ")
    parser.add_argument("--transcribe-only", action="store_true", help="只返回转写")
    parser.add_argument("--apps", type=Path, default=HERE / "applications.toml")
    parser.add_argument("--mic-config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args()
    if args.text is not None and args.transcribe_only:
        parser.error("--text 不能和 --transcribe-only 同时使用")

    try:
        run(args)
    except KeyboardInterrupt:
        return 130
    except (
        OSError, ValueError, KeyError, wave.Error, EOFError,
        MicrophoneError, SpeechError, DeepSeekError, RoutingError,
    ) as error:
        print(f"语音入口失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
