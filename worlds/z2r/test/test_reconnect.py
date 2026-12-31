import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from worlds._bizhawk.context import AuthStatus

from .. import Client

OLD_SEED, NEW_SEED = "old seed", "new seed"


def slot_data(seed: str) -> dict:
    return {"locations": {}, "rom_seed": seed}


class TestReconnect(unittest.TestCase):
    """Changing to another Z2R ROM or room: the slot data of the last connection must not be used for the next one."""

    def setUp(self) -> None:
        self.now = 1000.0
        self.writes: list = []
        self.death_link_updates: list[bool] = []
        self.signature = Client.SIGNATURE_MAGIC
        self.client = Client.Z2RClient()
        self.ctx = SimpleNamespace(
            bizhawk_ctx=None, game="Z2R", team=0, slot=1, slot_data=slot_data(OLD_SEED), finished_game=False,
            auth_status=AuthStatus.NOT_AUTHENTICATED, server=SimpleNamespace(socket=SimpleNamespace(closed=False)),
            command_processor=SimpleNamespace(commands={}), update_death_link=self.update_death_link)
        self.load_rom(NEW_SEED)

    async def update_death_link(self, on: bool) -> None:
        self.death_link_updates.append(on)  # the first thing the watcher does once it accepts the ROM

    async def nothing(self, *_args) -> None:
        pass

    async def memory_size(self, *_args) -> int:
        return 0x20000

    async def read(self, _ctx, reads):
        signature = self.signature + bytes([Client.SIGNATURE_VERSION, 0, 0, 0]) + b"Link".ljust(16, b"\0") \
            + self.rom_seed.encode().ljust(32, b"\0") + bytes(8)
        values = {Client.SIGNATURE_ADDRESS: signature, Client.HASH_ADDRESS: bytes([0xDA] * Client.HASH_LENGTH * 2),
                  Client.GAME_EVENT_ADDRESS: bytes([Client.GAME_EVENT_MAIN_LOOP]),
                  Client.GAME_MODE_ADDRESS: bytes([Client.HUD_MODE] * 2)}
        return [values[address] for address, _size, _domain in reads]

    async def guarded_read(self, *_args):
        return None  # ends the watcher's pass after the checks at its start

    async def guarded_write(self, _ctx, writes, _guards) -> bool:
        self.writes.extend(writes)
        return True

    def run_client(self, coroutine_function):
        others = ("sign_check", "hint_check", "item_text_check", "spell_hint_check", "death_check")
        with mock.patch.multiple(Client.bizhawk, read=self.read, guarded_read=self.guarded_read,
                                 guarded_write=self.guarded_write, get_memory_size=self.memory_size,
                                 set_message_interval=self.nothing), \
                mock.patch.multiple(self.client, **{name: self.nothing for name in others}), \
                mock.patch.object(Client, "learn_room_from", lambda ctx: None), \
                mock.patch.object(Client.time, "monotonic", lambda: self.now):
            return asyncio.run(coroutine_function(self.ctx))

    def load_rom(self, seed: str) -> bool:
        self.rom_seed = seed
        return self.run_client(self.client.validate_rom)

    def poll(self) -> None:
        self.run_client(self.client.game_watcher)
        self.now += 100.0

    def connected(self, seed: str) -> None:
        """What BizHawkClientContext.on_package does with a Connected packet."""
        self.ctx.slot_data = slot_data(seed)
        self.ctx.auth_status = AuthStatus.AUTHENTICATED
        self.client.on_package(self.ctx, "Connected", {})

    def test_old_slot_data_is_ignored_until_connected(self) -> None:
        for status in (AuthStatus.NOT_AUTHENTICATED, AuthStatus.NEED_INFO, AuthStatus.PENDING):
            with self.subTest(status=status), self.assertNoLogs(Client.logger, "ERROR"):
                self.ctx.slot_data = slot_data(OLD_SEED)
                self.ctx.auth_status = status
                self.poll()
                self.assertEqual((self.writes, self.death_link_updates), ([], []))

    def test_first_connection_to_the_new_seed_works(self) -> None:
        with self.assertNoLogs(Client.logger, "ERROR"):
            self.poll()
            self.connected(NEW_SEED)
            self.poll()
        self.assertEqual(self.writes, [])
        self.assertEqual(self.death_link_updates, [False])

    def test_real_mismatch_is_reported_once_per_connection(self) -> None:
        for _ in range(2):
            self.writes.clear()
            self.connected(OLD_SEED)
            with self.assertLogs(Client.logger, "ERROR") as logs:
                self.poll()
                self.poll()
            self.assertEqual(len(logs.output), 1)
            self.assertEqual(self.writes[0][1][1:], Client.hud_message_bytes("WRONG ROM FOR THIS SEED"))
        self.assertEqual(self.death_link_updates, [])

    def test_loading_a_rom_forgets_the_old_slot_data(self) -> None:
        self.ctx.slot_data = slot_data(OLD_SEED)
        self.assertTrue(self.load_rom(NEW_SEED))
        self.assertIsNone(self.ctx.slot_data)

    def test_another_games_rom_leaves_the_slot_data_alone(self) -> None:
        self.ctx.slot_data = slot_data(OLD_SEED)
        self.signature = b"\xff" * 4
        self.assertFalse(self.load_rom(NEW_SEED))
        self.assertEqual(self.ctx.slot_data, slot_data(OLD_SEED))

    def test_no_offline_text_on_a_new_rom_before_it_connects(self) -> None:
        self.ctx.slot_data = slot_data(OLD_SEED)
        self.load_rom(NEW_SEED)
        self.ctx.server = None
        self.poll()
        self.poll()
        self.assertEqual(self.writes, [])
