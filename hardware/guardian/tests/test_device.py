from io import BytesIO
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import wave

from hardware.guardian.common import now_ms
from hardware.guardian.memory import Graph
from hardware.guardian.safety import FallDetector, Safety
from hardware.guardian.sensors import heart_measurement, nmea_fix
from hardware.guardian.speech_bridge import CamMicrophone
from hardware.guardian.storage import Store
from hardware.guardian.transit import Transit


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "device.sqlite3")
        self.speaker = Mock()

    def test_fall_sequence_and_gait_recovery(self):
        motion = FallDetector()
        moving = (0, 0, 0)
        motion.sample((0, 0, 1), moving, 0)
        motion.sample((0, 0, 0.2), moving, .1)
        motion.sample((2.9, 0, 0), moving, .3)
        motion.sample((1, 0, 0), moving, .4)
        fall = motion.sample((1, 0, 0), moving, 2.5)
        self.assertEqual(fall["sensor_type"], "FALL_DETECT")
        for i in range(5):
            recovery = motion.sample((0, 0, 1.23), moving, 3 + i * .4)
            motion.sample((0, 0, 1), moving, 3.2 + i * .4)
        self.assertEqual(recovery["metrics"]["steps"], 5)

    def test_sos_and_fall_are_separate_and_survive_restart(self):
        safety = Safety(self.store, self.speaker, lambda: {"lat": 36.2, "lon": 117.2})
        stamp = now_ms()
        safety.event({"trace_id": "short", "sensor_type": "PHYSICAL_SOS", "timestamp_ms": stamp,
                      "metrics": {"held_ms":1999}})
        self.assertFalse(self.store.pending())
        safety.event({"trace_id":"hold", "sensor_type":"PHYSICAL_SOS","timestamp_ms":stamp,
                      "metrics":{"held_ms":2000}})
        restored = Safety(self.store, self.speaker, lambda: None)
        self.assertTrue(restored.busy())
        restored.tick(["hold"])
        self.assertFalse(restored.busy())
        fall = {"trace_id":"fall", "sensor_type":"FALL_DETECT", "timestamp_ms":stamp, "metrics":{}}
        restored.event(fall)
        self.assertTrue(restored.voice("我没事。"))
        self.assertEqual([item["event_id"] for item in self.store.pending()], ["hold"])
        restored.event({**fall, "trace_id":"fall2"})
        with patch("hardware.guardian.safety.now_ms", return_value=stamp + 16_000):
            restored.tick()
        self.assertIn("fall2", self.store.active_alerts())

    def test_encrypted_graph_two_hop_and_taboo(self):
        graph = Graph(self.root, self.store)
        name = "邻居杜婶"
        memory = {"nodes":[{"type":"PERSON","name":name},{"type":"LOCATION","name":"家乡村庄"},
                           {"type":"EVENT","name":"春节团圆"},{"type":"EVENT","name":"受伤往事"}],
                  "edges":[{"source":name,"target":"家乡村庄","relation":"住在"},
                           {"source":"家乡村庄","target":"春节团圆","relation":"发生"},
                           {"source":"家乡村庄","target":"受伤往事","relation":"发生"}],
                  "mood":"low"}
        for _ in range(3):
            graph.remember(memory, ["受伤"])
        recalled = graph.recall(f"想起{name}", ["受伤"])
        self.assertEqual({item["canonical_name"] for item in recalled}, {name, "家乡村庄", "春节团圆"})
        self.assertNotIn(name.encode(), (self.root / "graph.sqlite3").read_bytes())
        self.assertEqual(len([item for item in self.store.pending() if item["kind"]=="care"]), 1)
        changes = graph.changes(["春节团圆"])
        self.assertNotIn("春节团圆", str(changes))
        self.assertTrue(all(len(item["data"]["edges"]) <= 1 for item in changes))

    def test_nmea_and_heart_formats(self):
        data="GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W"
        fix=nmea_fix("$"+data+"*6A")
        self.assertAlmostEqual(fix["lat"], 48.1173)
        self.assertEqual(fix["heading_deg"], 84.4)
        self.assertIsNone(nmea_fix("$"+data+"*00"))
        self.assertEqual(heart_measurement(bytes([0,78])),78)
        self.assertEqual(heart_measurement(bytes([1,1,1])),257)
        self.assertIsNone(heart_measurement(bytes([4,78])))

    def test_camera_audio_segmentation(self):
        mic=CamMicrophone(300)
        talk=struct.pack("<320h", *([-2000,2000]*160))
        quiet=bytes(640)
        clips=[clip for frame in [quiet]*10+[talk]*20+[quiet]*32 if (clip:=mic.accept(frame)) is not None]
        self.assertEqual(len(clips),1)
        with wave.open(BytesIO(clips[0]),"rb") as wav:
            self.assertEqual((wav.getframerate(),wav.getnchannels()),(16000,1))

    def test_transit_direction_eta_and_riding(self):
        position={"lat":36.2,"lon":117.2}
        same={"station_name":"体育馆","position":position,"remain_stops":1,"remain_mins":2}
        provider=Mock()
        provider.lookup.return_value=[{**same,"direction":"医院"},{**same,"direction":"车站"}]
        bus=Transit(self.store,self.speaker,lambda:position,"",feed=provider)
        self.assertEqual(bus.query({"line_name":"302"})["status"],"clarify")
        self.assertIn("看清车头牌",bus.query({"line_name":"302","direction":"医院"})["text"])
        points=[{"lat":36.2,"lon":117.2+i*.003} for i in range(4)]
        bus.start_trip({"line_name":"302","direction":"医院","stops":[{"position":p,"name":str(i)} for i,p in enumerate(points)]})
        bus.boarded()
        for position in points[1:]:
            bus.update(position)
        speech=" ".join(call.args[0] for call in self.speaker.say.call_args_list)
        self.assertIn("还有两站",speech)
        self.assertIn("下一站",speech)
        self.assertEqual(self.store.get("transit_trip")["phase"],"arrived")
