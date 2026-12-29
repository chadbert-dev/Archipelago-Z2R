import unittest

from Fill import distribute_items_restrictive
from test.general import gen_steps, setup_multiworld

from .. import Z2RWorld
from ..Items import ELEVATOR_ITEMS, FILLER_ITEMS, ITEM_TABLE
from ..Locations import GOAL_EVENT
from .bases import Z2RTestBase
from .test_generation import TestGeneration


class TestPalaceElevators(TestGeneration):
    """A seed with palace elevators on, and so two item rooms in each of palaces 1 to 6."""
    sample = "sample7.yaml"

    def test_one_of_each_elevator_is_in_the_pool(self) -> None:
        names = [item.name for item in self.multiworld.itempool]
        for name in ELEVATOR_ITEMS:
            self.assertEqual(names.count(name), 1, name)

    def test_each_palace_needs_its_own_elevator(self) -> None:
        for number in range(1, 7):
            elevator = f"Palace {number} Elevator"
            locations = [f"PALACE{number}:{part}" for part in ("item1", "item2", "crystal")]
            with self.subTest(elevator):
                self.multiworld.state = self.multiworld.get_all_state(False)
                self.remove_by_name(elevator)
                for location in locations:
                    self.assertFalse(self.can_reach_location(location), location)
                for other in set(range(1, 7)) - {number}:
                    self.assertTrue(self.can_reach_location(f"PALACE{other}:item1"), f"palace {other}")
                self.collect_by_name(elevator)
                for location in locations:
                    self.assertTrue(self.can_reach_location(location), location)

    def test_the_goal_needs_the_great_palace_elevator(self) -> None:
        self.collect_all_but(["Great Palace Elevator", GOAL_EVENT])
        self.assertFalse(self.can_reach_location(GOAL_EVENT))
        self.collect_by_name("Great Palace Elevator")
        self.assertTrue(self.can_reach_location(GOAL_EVENT))

    def test_slot_data(self) -> None:
        self.assertTrue(self.world.fill_slot_data()["add_palace_elevators"])


class TestElevatorsOff(Z2RTestBase):
    def test_no_elevators(self) -> None:
        self.assertFalse(set(ELEVATOR_ITEMS) & {item.name for item in self.multiworld.itempool})
        self.assertFalse(self.world.fill_slot_data()["add_palace_elevators"])


class TestOverflow(Z2RTestBase):
    """What is left out when the items don't fit, with or without elevators."""
    sample = "sample7.yaml"

    BASE = ["Glove", "Palace 1 Elevator", "Candle", *["Heart Container"] * 4, "Shield Spell", "Life Spell", "Cross"]

    def left(self, overflow: int) -> list[str]:
        candidates = list(self.BASE)
        self.world._make_room(candidates, len(candidates) - overflow)
        return candidates

    def test_everything_fits(self) -> None:
        for overflow in (-2, 0):
            self.assertEqual(self.left(overflow), self.BASE)

    def test_only_as_many_heart_containers_as_needed(self) -> None:
        for overflow in range(1, 5):
            left = self.left(overflow)
            self.assertEqual(left.count("Heart Container"), 4 - overflow)
            self.assertIn("Shield Spell", left)
            self.assertIn("Life Spell", left)

    def test_one_spell_at_random(self) -> None:
        removed = set()
        for _ in range(50):
            left = self.left(5)
            self.assertNotIn("Heart Container", left)
            gone = {"Shield Spell", "Life Spell"} - set(left)
            self.assertEqual(len(gone), 1)
            removed |= gone
        self.assertEqual(removed, {"Shield Spell", "Life Spell"})

    def test_both_spells(self) -> None:
        self.assertEqual(self.left(6), ["Glove", "Palace 1 Elevator", "Candle", "Cross"])

    def test_elevators_are_never_dropped(self) -> None:
        self.world.options.locations.value = dict(list(self.world.options.locations.value.items())[:5])
        with self.assertRaisesRegex(Exception, "too few"):
            self.world.create_items()


class TestOverflowWithoutElevators(Z2RTestBase):
    def test_heart_containers_are_left_out_first(self) -> None:
        # two locations fewer than the seed has, starting from a pool with nothing left over
        items = [item.name for item in self.multiworld.itempool]
        filler = sum(name in FILLER_ITEMS for name in items)
        names = [name for name, _ in self.world.options.locations.value.items() if not name.endswith(":crystal")]
        for name in names[:filler + 2]:
            del self.world.options.locations.value[name]
        self.multiworld.itempool.clear()
        self.world.create_items()
        after = [item.name for item in self.multiworld.itempool]
        self.assertEqual(after.count("Heart Container"), items.count("Heart Container") - 2)
        for name in ("Shield Spell", "Fire Spell"):  # Life Spell is a starting item here
            self.assertIn(name, after)


class TestElevatorFill(unittest.TestCase):
    def test_fills_with_priority_palace_locations(self) -> None:
        base = Z2RTestBase()
        base.sample = "sample7.yaml"
        base.world_setup()
        options = dict(base.options)
        options["priority_locations"] = [name for name in options["locations"] if ":item" in name
                                         and name.startswith("PALACE")]
        for seed in range(30):
            with self.subTest(seed):
                multiworld = setup_multiworld(Z2RWorld, gen_steps, seed, options)
                distribute_items_restrictive(multiworld)
                self.assertTrue(multiworld.can_beat_game())
                placed = [location.item for location in multiworld.get_filled_locations()]
                self.assertEqual(sum(item.name in ELEVATOR_ITEMS for item in placed), 7)
                self.assertTrue(all(ITEM_TABLE[name].address is None for name in ELEVATOR_ITEMS))
