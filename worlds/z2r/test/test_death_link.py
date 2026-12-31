import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from worlds._bizhawk.context import AuthStatus

from .. import Client
from .bases import Z2RTestBase

EVENT, MODE, MODE_CURRENT = 0x076C, 0x0736, 0x0737
DIALOG_TYPE, DIALOG_STEP, SIDE_VIEW_STATE = 0x074C, 0x0524, 0x00B5
SIDE_VIEW, OVERWORLD = 0x0B, 0x05


class TestDeathLink(unittest.TestCase):
    """Runs the whole game watcher against fake RAM, with the guards enforced."""

    def setUp(self) -> None:
        self.ram = {EVENT: 1, MODE: SIDE_VIEW, MODE_CURRENT: SIDE_VIEW, SIDE_VIEW_STATE: 1, Client.LIFE_ADDRESS: 100,
                    Client.LIVES_ADDRESS: 3}
        self.now = 1000.0
        self.sent: list[str] = []
        self.messages: list[str] = []
        self.client = Client.Z2RClient()
        self.ctx = SimpleNamespace(
            bizhawk_ctx=None, game="Z2R", team=0, slot=1, tags=set(), finished_game=False,
            server=SimpleNamespace(socket=SimpleNamespace(closed=False)), auth_status=AuthStatus.AUTHENTICATED,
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
        """The game's death: event 2 with the mode counting up, then side view again. With no lives left, the game over
        screen comes first."""
        self.ram[Client.DYING_ADDRESS] = 0
        self.ram[EVENT] = 2
        for mode in (0, 2, 3, 3, 3, 4, 5):
            self.ram[MODE] = self.ram[MODE_CURRENT] = mode
            if mode == 5:
                self.ram[Client.LIVES_ADDRESS] -= 1
                if self.ram[Client.LIVES_ADDRESS]:
                    self.ram[EVENT] = 6
            self.poll()
        if not self.ram[Client.LIVES_ADDRESS]:
            for mode in (9, 9, 9):  # the game over screen
                self.ram[MODE] = self.ram[MODE_CURRENT] = mode
                self.poll()
            self.ram.update({EVENT: 0, Client.LIVES_ADDRESS: 3})  # continue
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

    def sent_after_each_death(self, deaths: int) -> list[int]:
        counts = []
        for _ in range(deaths):
            self.play_death()
            counts.append(len(self.sent))
        return counts

    def test_amnesty_forgives_that_many_deaths_each_time(self) -> None:
        for amnesty, expected in ((0, [1, 2, 3, 4]), (1, [0, 1, 1, 2]), (3, [0, 0, 0, 1, 1, 1, 1, 2])):
            with self.subTest(amnesty):
                self.setUp()
                self.ctx.slot_data["death_link_amnesty"] = amnesty
                self.assertEqual(self.sent_after_each_death(len(expected)), expected)

    def test_amnesty_says_how_many_are_left(self) -> None:
        self.ctx.slot_data["death_link_amnesty"] = 2
        self.sent_after_each_death(3)
        self.assertEqual(self.messages, ["DeathLink: death forgiven, 1 left",
                                         "DeathLink: death forgiven, the next one is sent"])

    def test_received_deaths_do_not_use_up_amnesty(self) -> None:
        self.ctx.slot_data["death_link_amnesty"] = 1
        for _ in range(3):
            self.receive()
            self.poll()
            self.play_death()
            self.now += Client.LINKED_DEATH_SECONDS
        self.assertEqual(self.sent_after_each_death(2), [0, 1])

    def test_no_amnesty_used_while_off(self) -> None:
        self.ctx.slot_data["death_link_amnesty"] = 1
        self.client.death_link_override = False
        self.sent_after_each_death(2)
        self.client.death_link_override = None
        self.assertEqual(self.sent_after_each_death(2), [0, 1])

    def test_game_over_is_sent_once_and_deaths_are_not(self) -> None:
        # the amnesty is ignored
        self.ctx.slot_data.update({"death_link_on_game_over": True, "death_link_amnesty": 5})
        self.assertEqual(self.sent_after_each_death(6), [0, 0, 1, 1, 1, 2])
        self.assertEqual(self.sent[0], "Link alias got a game over.")
        self.assertEqual(self.messages, [])

    def test_game_over_from_a_received_death_is_not_sent(self) -> None:
        self.ctx.slot_data["death_link_on_game_over"] = True
        self.ram[Client.LIVES_ADDRESS] = 1
        self.receive()
        self.poll()
        self.assertTrue(self.killed())
        self.play_death()
        self.assertEqual(self.sent, [])
        self.now += Client.LINKED_DEATH_SECONDS
        self.assertEqual(self.sent_after_each_death(3), [0, 0, 1])  # the next one is Link's own

    def test_quitting_is_not_a_game_over(self) -> None:
        self.ctx.slot_data["death_link_on_game_over"] = True
        self.ram.update({EVENT: 2, MODE: 5, MODE_CURRENT: 5, Client.LIVES_ADDRESS: 1})
        self.poll(3)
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
        slot_data = self.world.fill_slot_data()
        self.assertIs(slot_data["death_link"], False)
        self.assertEqual(slot_data["death_link_amnesty"], 0)
        self.assertIs(slot_data["death_link_on_game_over"], False)


class TestDeathLinkOn(Z2RTestBase):
    def world_setup(self, *args, **kwargs) -> None:
        with mock.patch("yaml.safe_load", side_effect=self.load_with_death_link):
            super().world_setup(*args, **kwargs)

    @staticmethod
    def load_with_death_link(stream):
        import yaml
        data = yaml.load(stream, yaml.SafeLoader)
        if "Z2R" in data:
            data["Z2R"].update({"death_link": True, "death_link_amnesty": 10, "death_link_on_game_over": True})
        return data

    def test_slot_data(self) -> None:
        slot_data = self.world.fill_slot_data()
        self.assertIs(slot_data["death_link"], True)
        self.assertEqual(slot_data["death_link_amnesty"], 10)
        self.assertIs(slot_data["death_link_on_game_over"], True)
