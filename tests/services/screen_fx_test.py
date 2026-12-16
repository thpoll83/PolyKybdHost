"""services/screen_fx: the cmd 52 request a spec encodes to, and the checks that match
the firmware's limits (qmk_firmware base/screen_fx_plan.c)."""
import unittest

from polyhost.services import screen_fx as fx


class EncodeTest(unittest.TestCase):
    def test_byte_layout(self):
        spec = {"sprites": [["#"]], "count": 7, "vx": -1.25, "vy": 2, "jitter": 0.5,
                "drift": 3, "period": 9, "spawn": "top", "life": 40, "halo": False,
                "frame_ms": 300}
        b = fx.encode(spec, 300)
        self.assertEqual(len(b), fx.PAYLOAD_LEN)
        self.assertEqual(list(b[:16]), [1, 7, 1, 0xFB, 8, 2, 3, 9, 0, 40, 0, 0,
                                        0x2C, 0x01, 0x2C, 0x01])
        self.assertEqual(b[16:24], bytes([0, 0, 0, 0x10, 0, 0, 0, 0]))   # a dot at (3, 3)
        self.assertEqual(b[24:], bytes(24))                             # unused sprites

    def test_a_sprite_is_centred_in_its_cell(self):
        self.assertEqual(fx.sprite_rows(["###", "#.#", "###"]),
                         bytes([0, 0, 0x38, 0x28, 0x38, 0, 0, 0]))
        self.assertEqual(fx.sprite_rows(["#" * 8] * 8), bytes([0xFF] * 8))

    def test_every_preset_encodes(self):
        for name in fx.preset_names():
            self.assertEqual(len(fx.encode(fx.preset(name), 60)), fx.PAYLOAD_LEN, name)

    def test_preset_returns_a_copy(self):
        fx.preset("snow")["count"] = 1
        self.assertEqual(fx.preset("snow")["count"], 18)

    def test_limits(self):
        base = {"sprites": [["#"]], "vy": 1}
        bad = [
            {"count": 0}, {"count": 49}, {"vy": 8.25}, {"vx": -8.25}, {"vy": 1.1},
            {"jitter": 4.25}, {"jitter": -1}, {"drift": 5}, {"period": 3}, {"period": 65},
            {"life": 256}, {"frame_ms": 99}, {"frame_ms": 1001}, {"halo": 1},
            {"spawn": "middle"}, {"sprites": []}, {"sprites": [["#"]] * 5},
            {"sprites": [["#########"]]}, {"sprites": [["#"]] * 1 + [["x"]]},
            {"sprites": [["..."]]}, {"sprites": [["#"] * 9]}, {"colour": "red"},
            {"vy": True}, {"count": 3.0}, {"vx": 1e308}, {"vx": float("inf")},
            {"vy": float("-inf")}, {"vx": float("nan")}, {"jitter": float("inf")},
        ]
        for extra in bad:
            with self.assertRaises(ValueError, msg=extra):
                fx.encode({**base, **extra}, 60)
        for seconds in (0, 301, True, 1.5, "60"):
            with self.assertRaises(ValueError, msg=seconds):
                fx.encode(base, seconds)
        fx.encode({**base, "count": 48, "vy": 8, "jitter": 4, "drift": 4, "period": 64,
                   "life": 255, "frame_ms": 1000, "sprites": [["#"]] * 4}, 300)

    def test_per_key(self):
        b = fx.encode({"sprites": [["#"]], "count": 48, "vy": 2, "per_key": True,
                       "halo": False}, 10)
        # count 48, spawn 4 (anywhere, the default with per_key), flags bit 1 only
        self.assertEqual((b[1], b[8], b[10]), (48, 4, 0x02))
        b = fx.encode({"sprites": [["#"]], "per_key": True, "spawn": "anywhere"}, 10)
        self.assertEqual(b[10], 0x03)   # with the halo
        self.assertEqual(fx.encode({"sprites": [["#"]], "vy": 1}, 10)[10], 0x01)
        for bad in ({"spawn": "top", "vy": 1}, {"spawn": "burst", "speed": 1, "life": 9},
                    {"per_key": 1}, {"per_key": "yes"}):
            with self.assertRaises(ValueError, msg=bad):
                fx.encode({"sprites": [["#"]], "per_key": True, **bad}, 10)

    def test_scale(self):
        sprites = [["#"], ["##"], ["#"]]
        enc = lambda **kw: fx.encode({"sprites": sprites, "vy": 1, **kw}, 10)
        self.assertEqual(enc()[10], 0x01)                     # halo only
        self.assertEqual(enc(scale=1)[10], 0x01)
        self.assertEqual(enc(scale=2)[10], 0x01 | 0x70)       # sprites 0..2 doubled
        self.assertEqual(enc(scale=[1, 2, 1])[10], 0x01 | 0x20)
        self.assertEqual(enc(scale=[2, 1, 2], halo=False)[10], 0x50)
        self.assertEqual(enc(scale=4)[10], 0x01 | 0x04 | 0x70)
        self.assertEqual(enc(scale=[1, 4, 1])[10], 0x01 | 0x04 | 0x20)
        self.assertEqual(enc(scale=[2, 1, 1], smooth=True)[10], 0x01 | 0x08 | 0x10)
        self.assertEqual(enc(scale=4, smooth=True, halo=False)[10], 0x04 | 0x08 | 0x70)
        for bad in (3, 0, 8, True, 1.0, "2", [2, 2], [1, 2, 1, 2], [1, 3, 1], [1, True, 1],
                    [2, 4, 1]):
            with self.assertRaises(ValueError, msg=bad):
                enc(scale=bad)
        for bad in ({"smooth": True}, {"smooth": True, "scale": 1}, {"smooth": 1, "scale": 2}):
            with self.assertRaises(ValueError, msg=bad):
                enc(**bad)

    def test_blizzard_is_per_key(self):
        b = fx.encode(fx.preset("blizzard"), 60)
        self.assertEqual(b[10] & 0x02, 0x02)
        self.assertEqual(b[8], fx.SPAWNS.index("anywhere"))

    def test_burst_and_gravity(self):
        spec = {"sprites": [["#"]], "spawn": "burst", "speed": 2.5, "vy": -0.5,
                "gravity": 0.25, "life": 12}
        b = fx.encode(spec, 10)
        # op, count, sprites, vx = speed 10, vy -2, jitter, drift, period, spawn 5, life 12,
        # flags (halo), gravity 1
        self.assertEqual(list(b[:12]), [1, 18, 1, 10, 0xFE, 0, 0, 16, 5, 12, 1, 1])
        for bad in ({"life": 0}, {"speed": 0}, {"vx": 1}, {"speed": None}):
            s = {**spec, **bad}
            if bad.get("speed", 1) is None:
                del s["speed"]
            with self.assertRaises(ValueError, msg=bad):
                fx.encode(s, 10)
        with self.assertRaises(ValueError):   # speed belongs to a burst
            fx.encode({"sprites": [["#"]], "vy": 1, "speed": 1}, 10)
        for g in (1.25, -0.25, 0.1, float("inf")):
            with self.assertRaises(ValueError, msg=g):
                fx.encode({"sprites": [["#"]], "vy": 1, "gravity": g}, 10)
        # Gravity alone pulls a top spawn onto the board.
        fx.encode({"sprites": [["#"]], "gravity": 0.25}, 10)
        # A bottom spawn with gravity must rise 48 px: vy^2 >= 384 x gravity (quarter px).
        fx.encode({"sprites": [["#"]], "spawn": "bottom", "vy": -5, "gravity": 0.25}, 10)
        for vy, g in ((-4.75, 0.25), (-8, 1)):
            with self.assertRaises(ValueError, msg=(vy, g)):
                fx.encode({"sprites": [["#"]], "spawn": "bottom", "vy": vy, "gravity": g}, 10)

    def test_an_edge_spawn_must_move_onto_the_board(self):
        ok = [("top", 0, 1), ("bottom", 0, -1), ("left", 1, 0), ("right", -1, 0),
              ("anywhere", 0, 0)]
        bad = [("top", 0, 0), ("top", 0, -1), ("bottom", 0, 1), ("left", -1, 0),
               ("right", 0, 0)]
        for spawn, vx, vy in ok:
            fx.encode({"sprites": [["#"]], "spawn": spawn, "vx": vx, "vy": vy}, 5)
        for spawn, vx, vy in bad:
            with self.assertRaises(ValueError, msg=(spawn, vx, vy)):
                fx.encode({"sprites": [["#"]], "spawn": spawn, "vx": vx, "vy": vy}, 5)


if __name__ == "__main__":
    unittest.main()
