import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from .. import Client
from .bases import Z2RTestBase

EVENT, MODE, MODE_CURRENT = 0x076C, 0x0736, 0x0737
DIALOG_TYPE, DIALOG_STEP, SIDE_VIEW_STATE = 0x074C, 0x0524, 0x00B5
SIDE_VIEW, OVERWORLD = 0x0B, 0x05


class TestDeathLink(unittest.TestCase):
    """Runs the whole game watcher against fake RAM, with the guards enforced."""

    def setUp(self) -> None:
        self.ram = {EVENT: 1, MODE: SIDE_VIEW, MODE_CURRENT: SIDE_VIEW, SIDE_VIEW_STATE: 1, Client.LIFE_ADDRESS: 100}
        self.now = 1000.0
        self.sent: list[str] = []
        self.messages: list[str] = []
        self.client = Client.Z2RClient()
        self.ctx = SimpleNamespace(
            bizhawk_ctx=None, game="Z2R", team=0, slot=1, tags=set(), finished_game=False,
            server=SimpleNamespace(socket=SimpleNamespace(closed=False)),
            slot_data={"locations": {}, "death_link": True},
            slot_info={1: SimpleNamespace(name="Link", game="Z2R"), 2: SimpleNamespace(name="Zelda", game="Z2R")},
            player_names={1: "Link alias", 2: "Zelda"}, client_handler=self.client,
            update_death_link=self.update_death_link, send_death=self.send_death,
            check_locations=self.check_locations)

    async def update_death_link(self, on: bool) -> None:
        self.ctx.tags = {"DeathLink"} if on else set()

    async def check_locations(self, _locations) -> set[int]:
        return set()

    async def send_death(self, text: str = "") -> None:
        self.sent.append(text)

    async def read(self, _ctx, reads):
        return [bytes(self.ram.get(address + i, 0) for i in range(size)) for address, size, _domain in reads]

    def guards_hold(self, guards) -> bool:
        return all(self.ram.get(address + i, 0) == value
                   for address, values, _domain in guards for i, value in enumerate(values))

    async def guarded_read(self, ctx, reads, guards):
        return await self.read(ctx, reads) if self.guards_hold(guards) else None

    async def guarded_write(self, _ctx, writes, guards):
        if not self.guards_hold(guards):
            return False
        for address, values, _domain in writes:
            self.ram.update({address + i: value for i, value in enumerate(values)})
        return True

    async def display_message(self, _ctx, text: str) -> None:
        self.messages.append(text)

    def poll(self, times: int = 1) -> None:
        async def nothing(*_args) -> None:
            pass

        others = ("sign_check", "hint_check", "item_text_check", "spell_hint_check", "item_sprite_check",
                  "hud_message_check", "event_check", "received_items_check", "consumable_check")
        with mock.patch.multiple(Client.bizhawk, read=self.read, guarded_read=self.guarded_read,
                                 guarded_write=self.guarded_write, display_message=self.display_message), \
                mock.patch.multiple(self.client, **{name: nothing for name in others}), \
                mock.patch.object(Client, "learn_room_from", lambda ctx: None), \
                mock.patch.object(Client.time, "monotonic", lambda: self.now):
            for _ in range(times):
                asyncio.run(self.client.game_watcher(self.ctx))
                self.now += 0.1

    def receive(self, source: str = "Zelda") -> None:
        self.client.on_package(self.ctx, "Bounced", {"tags": ["DeathLink"], "data": {"source": source, "time": 1.0}})

    def killed(self) -> bool:
        return self.ram.get(Client.DYING_ADDRESS, 0) == 1 and self.ram[Client.LIFE_ADDRESS] == 0

    def play_death(self) -> None:
        """The game's death: event 2 with the mode counting up, then side view again."""
        self.ram[Client.DYING_ADDRESS] = 0
        self.ram[EVENT] = 2
        for mode in (0, 2, 3, 3, 3, 4, 5):
            self.ram[MODE] = self.ram[MODE_CURRENT] = mode
            self.poll()
        self.ram.update({EVENT: 1, MODE: SIDE_VIEW, MODE_CURRENT: SIDE_VIEW, Client.LIFE_ADDRESS: 100})
        self.poll()

    def test_received_death_kills_link_once(self) -> None:
        self.receive()
        self.receive()
        self.poll()
        self.assertTrue(self.killed())
        self.assertEqual(self.messages, ["DeathLink: Zelda died"])
        self.play_death()
        self.poll(5)
        self.assertFalse(self.killed())
        self.assertEqual(self.sent, [])  # not sent back

    def test_received_death_waits_until_link_can_die(self) -> None:
        blocked = {
            "overworld": {MODE: OVERWORLD, MODE_CURRENT: OVERWORLD},
            "wizard dialog": {DIALOG_TYPE: 2, DIALOG_STEP: 4},
            "level up menu": {DIALOG_TYPE: 1},
            "pause menu": {DIALOG_STEP: 1},
            "entering a room": {SIDE_VIEW_STATE: 0},
            "sinking in lava": {SIDE_VIEW_STATE: 2},
            "placing a crystal": {Client.CURRENT_MUSIC_ADDRESS: Client.CRYSTAL_FANFARE, Client.WORLD_ADDRESS: 3},
            "title screen": {EVENT: 0},
        }
        for name, state in blocked.items():
            with self.subTest(name):
                self.setUp()
                normal = {address: self.ram.get(address, 0) for address in state}
                self.ram.update(state)
                self.receive()
                self.poll(3)
                self.assertEqual(self.ram[Client.LIFE_ADDRESS], 100)
                self.assertFalse(self.killed())
                self.ram.update(normal)
                self.poll()
                self.assertTrue(self.killed())

    def test_not_killed_after_the_game_is_complete(self) -> None:
        self.ctx.finished_game = True
        self.ram[Client.GAME_COMPLETE_ADDRESS] = Client.GAME_COMPLETE_MASK
        self.receive()
        self.poll()
        self.assertFalse(self.killed())

    def test_own_death_is_not_received(self) -> None:
        for name in ("Link", "Link alias"):
            self.receive(name)
            self.poll()
            self.assertFalse(self.killed())

    def test_each_natural_death_is_sent_once(self) -> None:
        self.poll()
        self.play_death()
        self.assertEqual(self.sent, ["Link alias ran out of life."])
        self.play_death()
        self.assertEqual(len(self.sent), 2)

    def test_natural_death_after_a_linked_one_is_sent(self) -> None:
        self.receive()
        self.poll()
        self.play_death()
        self.play_death()
        self.assertEqual(len(self.sent), 1)

    def test_natural_death_settles_a_waiting_one(self) -> None:
        self.ram[DIALOG_TYPE] = 1
        self.receive()
        self.poll()
        self.ram[DIALOG_TYPE] = 0
        self.play_death()
        self.poll(3)
        self.assertEqual(self.sent, [])
        self.assertFalse(self.killed())

    def test_quitting_with_up_a_is_not_a_death(self) -> None:
        self.ram.update({EVENT: 2, MODE: 5, MODE_CURRENT: 5})
        self.poll()
        self.ram.update({MODE: 9, MODE_CURRENT: 9})
        self.poll()
        self.assertEqual(self.sent, [])

    def test_off_or_missing_does_nothing(self) -> None:
        for slot_data in ({"locations": {}, "death_link": False}, {"locations": {}}):
            self.ctx.slot_data = slot_data
            self.receive()
            self.poll()
            self.assertEqual(self.ctx.tags, set())
            self.assertFalse(self.killed())
            self.play_death()
            self.assertEqual(self.sent, [])

    def test_command_flips_it(self) -> None:
        processor = SimpleNamespace(ctx=self.ctx)
        self.ram.update({MODE: OVERWORLD, MODE_CURRENT: OVERWORLD})
        self.receive()
        Client.cmd_deathlink(processor)
        self.poll()
        self.assertEqual(self.ctx.tags, set())
        self.assertIsNone(self.client.pending_death)  # turning it off drops a waiting death
        Client.cmd_deathlink(processor)
        self.poll()
        self.assertEqual(self.ctx.tags, {"DeathLink"})

    def test_command_in_another_game(self) -> None:
        self.ctx.client_handler = None
        with self.assertLogs("Client", "WARNING"):
            Client.cmd_deathlink(SimpleNamespace(ctx=self.ctx))
        self.assertIsNone(self.client.death_link_override)


class TestDeathLinkDefault(Z2RTestBase):
    def test_off_when_the_yaml_does_not_have_it(self) -> None:
        self.assertIs(self.world.fill_slot_data()["death_link"], False)


class TestDeathLinkOn(Z2RTestBase):
    def world_setup(self, *args, **kwargs) -> None:
        with mock.patch("yaml.safe_load", side_effect=self.load_with_death_link):
            super().world_setup(*args, **kwargs)

    @staticmethod
    def load_with_death_link(stream):
        import yaml
        data = yaml.load(stream, yaml.SafeLoader)
        if "Z2R" in data:
            data["Z2R"]["death_link"] = True
        return data

    def test_slot_data(self) -> None:
        self.assertIs(self.world.fill_slot_data()["death_link"], True)
