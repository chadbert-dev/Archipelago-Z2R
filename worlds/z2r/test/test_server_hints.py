import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from worlds._bizhawk.context import AuthStatus

from .. import Client
from ..Items import ITEM_NAME_TO_ID
from ..Locations import LOCATION_NAME_TO_ID
from .bases import Z2RTestBase

EVENT, MODE, MODE_CURRENT = 0x076C, 0x0736, 0x0737
SIDE_VIEW, OVERWORLD = 0x0B, 0x05
GRASS, MIDO = "WEST_GRASS", "WEST_TOWN_MIDO:wizard"
HINT_INDEX, SPELL_INDEX, SIGN_INDEX = 32, 13, Client.TOWN_SIGN_INDEXES[4]
WEST_TABLE = 0xA000  # CPU addresses in bank 3
HINT, SPELL, SIGN, OTHER = 0xA200, 0xA300, 0xA400, 0xA500


def prg(address: int) -> int:
    return Client.BANK3_PRG + address - 0x8000


class TestServerHints(unittest.TestCase):
    """Runs the game watcher against a fake ROM and RAM, with the guards enforced."""

    def setUp(self) -> None:
        self.ram = {EVENT: 1, MODE: SIDE_VIEW, MODE_CURRENT: SIDE_VIEW}
        self.rom: dict[int, int] = {}
        self.now = 1000.0
        self.writable = True
        self.sent: list[dict] = []
        self.load_rom()
        items = {GRASS: (2, 999), "BAGU": (1, ITEM_NAME_TO_ID["Hammer"]), MIDO: (1, ITEM_NAME_TO_ID["Raft"])}
        names = {item_id: name for name, item_id in ITEM_NAME_TO_ID.items()}
        self.client = Client.Z2RClient()
        self.ctx = SimpleNamespace(
            bizhawk_ctx=None, game="Z2R", team=0, slot=1, tags=set(), finished_game=False, seed_name="1",
            server=SimpleNamespace(socket=SimpleNamespace(closed=False)), auth_status=AuthStatus.AUTHENTICATED,
            checked_locations=set(),
            slot_data={"locations": {MIDO: {"address": 0x077A, "mask": 0x01, "collected": 1}},
                       "hint_slots": [[HINT_INDEX]], "hint_places": {GRASS: "x", "BAGU": "y"},
                       "spell_hint_slots": {"Trophy": SPELL_INDEX}, "spell_hints": {"Trophy": "TROPHY AT$ZELDA$COAST"},
                       "spell_hint_locations": {"Trophy": [2, 777]}, "send_hints_to_server": True},
            # the progression item at GRASS is hinted first
            locations_info={LOCATION_NAME_TO_ID[name]: SimpleNamespace(player=player, item=item, flags=int(name == GRASS))
                            for name, (player, item) in items.items()},
            item_names=SimpleNamespace(lookup_in_game=lambda item, _game: names[item],
                                       lookup_in_slot=lambda _item, _slot: "Bow"),
            player_names={1: "Link", 2: "Zelda"}, update_death_link=self.nothing, send_msgs=self.send_msgs)

    async def nothing(self, *_args) -> None:
        pass

    async def send_msgs(self, msgs) -> None:
        self.sent.extend(msgs)

    def load_rom(self) -> None:
        def put(address: int, data: bytes) -> None:
            self.rom.update({address + i: value for i, value in enumerate(data)})

        put(Client.TEXT_TABLE_POINTERS, WEST_TABLE.to_bytes(2, "little") * 2)
        for index, address in ((HINT_INDEX, HINT), (SPELL_INDEX, SPELL), (SIGN_INDEX, SIGN)):
            put(prg(WEST_TABLE + index * 2), address.to_bytes(2, "little"))
        put(prg(HINT), Client.hint_bytes("AP HINT", 0))
        put(prg(SPELL), Client.spell_hint_bytes("AP HINT", "Trophy"))
        put(prg(SIGN), Client.legacy_sign_bytes(Client.OTHER_ITEM_SIGN, 4))

    async def read(self, _ctx, reads):
        return [bytes((self.ram if domain == Client.RAM else self.rom).get(address + i, 0) for i in range(size))
                for address, size, domain in reads]

    async def guarded_read(self, ctx, reads, guards):
        held = all(self.ram.get(address + i, 0) == value
                   for address, values, _domain in guards for i, value in enumerate(values))
        return await self.read(ctx, reads) if held else None

    async def guarded_write(self, _ctx, writes, _guards):
        if self.writable:
            for address, values, _domain in writes:
                self.rom.update({address + i: value for i, value in enumerate(values)})
        return self.writable

    def poll(self, seconds: float = 0.1) -> None:
        others = ("item_text_check", "item_sprite_check", "location_check", "death_link_check", "hud_message_check",
                  "event_check", "received_items_check", "consumable_check", "server_offline_check")
        with mock.patch.multiple(Client.bizhawk, read=self.read, guarded_read=self.guarded_read,
                                 guarded_write=self.guarded_write), \
                mock.patch.multiple(self.client, **{name: self.nothing for name in others}), \
                mock.patch.object(Client, "learn_room_from", lambda ctx: None), \
                mock.patch.object(Client.time, "monotonic", lambda: self.now):
            asyncio.run(self.client.game_watcher(self.ctx))
        self.now += seconds

    def talk(self, pointer: int, dialog: int = 2) -> list[dict]:
        """Open a dialog at `pointer`, close it, and return what was sent."""
        self.sent.clear()
        self.ram.update({0x074C: dialog, 0x0569: pointer & 0xFF, 0x056A: pointer >> 8})
        self.poll()
        self.ram[0x074C] = 0
        self.poll()
        return list(self.sent)

    @staticmethod
    def hint(location_id: int, player: int = 1) -> list[dict]:
        return [{"cmd": "CreateHints", "locations": [location_id], "player": player}]

    def test_each_kind_of_hint_is_sent_when_read(self) -> None:
        self.poll()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.talk(HINT), self.hint(LOCATION_NAME_TO_ID[GRASS]))
        self.assertEqual(self.talk(SPELL), self.hint(777, player=2))  # in another player's world
        self.assertEqual(self.talk(SIGN, dialog=4), self.hint(LOCATION_NAME_TO_ID[MIDO]))

    def test_the_whole_text_counts_and_nothing_past_it(self) -> None:
        for address, size in ((HINT, Client.HINT_SIZE), (SPELL, Client.SPELL_HINT_SIZE), (SIGN, Client.SIGN_SIZE)):
            for offset, expected in ((-1, 0), (0, 1), (size // 2, 1), (size - 1, 1), (size, 0)):
                with self.subTest(address=address, offset=offset):
                    self.setUp()
                    self.poll()
                    self.assertEqual(len(self.talk(address + offset)), expected)

    def test_nothing_is_sent_when_no_hint_is_being_read(self) -> None:
        self.poll()
        self.assertEqual(self.talk(OTHER), [])
        self.assertEqual(self.talk(HINT, dialog=0), [])
        self.assertEqual(self.talk(HINT, dialog=1), [])  # the level up menu, with the address of an earlier dialog
        self.ram.update({MODE: OVERWORLD, MODE_CURRENT: OVERWORLD})
        self.assertEqual(self.talk(HINT), [])

    def test_nothing_is_sent_with_the_option_off_or_missing(self) -> None:
        self.ctx.slot_data["send_hints_to_server"] = False
        self.poll()
        self.assertEqual(self.talk(HINT) + self.talk(SPELL) + self.talk(SIGN), [])
        del self.ctx.slot_data["send_hints_to_server"]
        self.assertEqual(self.talk(HINT) + self.talk(SPELL) + self.talk(SIGN), [])

    def test_a_checked_location_is_not_sent(self) -> None:
        self.poll()
        self.ctx.checked_locations = {LOCATION_NAME_TO_ID[GRASS], LOCATION_NAME_TO_ID[MIDO]}
        self.assertEqual(self.talk(HINT) + self.talk(SIGN), [])

    def test_another_players_location_with_a_checked_id_is_sent(self) -> None:
        self.ctx.checked_locations = {777}  # location IDs are only unique within a game
        self.poll()
        self.assertEqual(self.talk(SPELL), self.hint(777, player=2))

    def test_a_spell_item_at_no_location_is_not_sent(self) -> None:
        self.ctx.slot_data["spell_hint_locations"] = {}
        self.poll()
        self.assertEqual(self.talk(SPELL), [])

    def test_a_hint_is_sent_once_per_connection(self) -> None:
        self.poll()
        self.assertEqual(len(self.talk(HINT)), 1)
        self.assertEqual(self.talk(HINT), [])
        self.client.on_package(self.ctx, "Connected", {})
        self.assertEqual(len(self.talk(HINT)), 1)

    def test_a_hint_read_while_disconnected_is_sent_on_the_next_read(self) -> None:
        self.poll()
        self.ctx.server.socket.closed = True
        self.assertEqual(self.talk(HINT), [])
        self.ctx.server.socket.closed = False
        self.assertEqual(len(self.talk(HINT)), 1)

    def test_a_restarted_client_knows_the_texts_already_in_the_rom(self) -> None:
        self.poll()
        self.client = Client.Z2RClient()
        self.writable = False
        self.poll()
        self.assertEqual(self.talk(HINT), self.hint(LOCATION_NAME_TO_ID[GRASS]))

    def test_an_unfilled_placeholder_is_not_sent(self) -> None:
        self.writable = False
        self.poll()
        self.assertEqual(self.talk(HINT) + self.talk(SPELL) + self.talk(SIGN), [])

    def test_a_reloaded_rom_shows_the_placeholder_again(self) -> None:
        self.poll()
        self.load_rom()
        self.assertEqual(self.talk(HINT), [])
        self.now += Client.SIGN_RECHECK_SECONDS
        self.poll()
        self.assertEqual(self.talk(HINT), self.hint(LOCATION_NAME_TO_ID[GRASS]))

    def test_a_hint_that_moved_follows_the_text_in_the_rom(self) -> None:
        self.poll()
        self.ctx.checked_locations = {LOCATION_NAME_TO_ID[GRASS]}
        self.now += Client.SIGN_RECHECK_SECONDS
        self.writable = False  # the new text can't be written yet, so the old one (now checked) is still there
        self.assertEqual(self.talk(HINT), [])
        self.now += Client.SIGN_RECHECK_SECONDS
        self.writable = True
        self.poll()
        self.assertEqual(self.talk(HINT), self.hint(LOCATION_NAME_TO_ID["BAGU"]))


class TestServerHintOptions(Z2RTestBase):
    def test_off_unless_the_yaml_turns_it_on(self) -> None:
        self.assertIs(self.world.fill_slot_data()["send_hints_to_server"], False)
        self.world.options.send_hints_to_server.value = 1
        self.assertIs(self.world.fill_slot_data()["send_hints_to_server"], True)

    def test_spell_hint_locations_match_the_placed_items(self) -> None:
        location = next(loc for loc in self.multiworld.get_unfilled_locations(self.player) if loc.address is not None)
        trophy = self.world.create_item("Trophy")
        location.place_locked_item(trophy)
        self.assertEqual(self.world.fill_slot_data()["spell_hint_locations"]["Trophy"],
                         (self.player, location.address))
