import unittest

from services.lore_knowledge_service import (
    build_default_knowledge_fields,
    build_default_knowledge_paragraph,
    build_faction_lore_summary,
    build_knowledge_layers,
)
from services.world_places import (
    build_relevant_faction_lore,
    get_effective_faction_context,
    get_geography_entry,
    load_geography_data,
)


class LoreTests(unittest.TestCase):
    def test_default_knowledge_paragraph_reflects_role_and_place(self):
        paragraph = build_default_knowledge_paragraph(
            race="Scorchlander",
            faction="United Cities",
            job="Samurai Captain",
            context={"environment": {"town_name": "Heft", "biome": "Great Desert"}},
        )
        self.assertIn("local law", paragraph)
        self.assertIn("Heft", paragraph)
        self.assertIn("United Cities", paragraph)

    def test_lore_grounded_knowledge_fields_use_world_lore_for_uc_samurai(self):
        fields = build_default_knowledge_fields(
            race="Scorchlander",
            faction="United Cities",
            job="Samurai Elite",
            context={"environment": {"town_name": "Heft", "biome": "Great Desert"}},
            seed=12345,
        )
        self.assertIn("Emperor", fields["Knowledge"])
        self.assertIn("Taxes", fields["FactionRules"])
        self.assertIn("property", fields["HiddenKnowledge"].lower() or "fear")

    def test_lore_grounded_knowledge_fields_include_faction_laws(self):
        fields = build_default_knowledge_fields(
            race="Scorchlander",
            faction="United Cities",
            job="Samurai Elite",
            context={"environment": {"town_name": "Heft", "biome": "Great Desert"}},
        )
        self.assertIn("Taxes", fields["FactionRules"])
        self.assertIn("Debt", fields["FactionRules"])

    def test_knowledge_layers_include_common_regional_faction_and_role(self):
        layers = build_knowledge_layers(
            race="Greenlander",
            faction="The Holy Nation",
            job="High Paladin",
            context={"environment": {"town_name": "Bad Teeth", "biome": "Okran's Pride"}},
            geography_data={
                "locations": [
                    {
                        "name": "Bad Teeth",
                        "region": "Okran's Pride",
                        "controlling_faction": "The Holy Nation",
                        "status": "fortified",
                        "hazards": ["border suspicion"],
                        "known_for": ["frontier garrison"],
                        "notes_regional": "Bad Teeth is a tense border city.",
                    }
                ]
            },
        )
        self.assertIn("factions", layers["CommonKnowledge"].lower() or "world")
        self.assertIn("Bad Teeth", layers["RegionalKnowledge"])
        self.assertIn("Okran", layers["FactionKnowledge"])
        self.assertIn("patrol", layers["RoleKnowledge"].lower())
        self.assertIn("Okran", layers["FactionRules"])

    def test_knowledge_fields_format_cleanly_and_use_display_faction_names(self):
        fields = build_default_knowledge_fields(
            race="Greenlander",
            faction="The Holy Nation",
            job="Holy Sentinel",
            context={"environment": {"town_name": "Stack"}},
            seed=12345,
        )
        self.assertNotIn("..", fields["Knowledge"])
        self.assertNotIn("united_cities:", fields["Knowledge"])
        self.assertNotIn("shek_kingdom:", fields["Knowledge"])
        self.assertIn("United Cities:", fields["Knowledge"])
        self.assertIn("Shek Kingdom:", fields["Knowledge"])

    def test_geography_lookup_finds_bad_teeth(self):
        entry = get_geography_entry("Bad Teeth", load_geography_data())
        self.assertEqual(entry.get("controlling_faction"), "The Holy Nation")
        self.assertEqual(entry.get("region"), "Okran's Pride")

    def test_relevant_faction_lore_is_deduped_and_limited(self):
        lore = build_relevant_faction_lore(
            ["Shek Kingdom", "Nameless", "Shek Kingdom", "Mongrel", "United Cities"],
            player_faction_desc="",
            max_factions=3,
            build_summary_fn=build_faction_lore_summary,
        )
        self.assertIn("RELEVANT FACTION LORE", lore)
        self.assertIn("Shek Kingdom", lore)
        self.assertIn("United Cities", lore)
        self.assertNotIn("The Holy Nation", lore)

    def test_relevant_faction_lore_skips_player_faction_when_custom_desc_exists(self):
        lore = build_relevant_faction_lore(
            ["Nameless", "Shek Kingdom"],
            player_faction_desc="We are the drifters of the Hub.",
            max_factions=4,
            build_summary_fn=build_faction_lore_summary,
        )
        self.assertNotIn("The Player", lore)
        self.assertIn("Shek Kingdom", lore)
        self.assertIn("Shek value strength and battle above all else", lore)
        self.assertNotIn("The Holy Nation", lore)

    def test_effective_faction_context_prefers_campaign_player_faction_description(self):
        text = get_effective_faction_context(
            "Hiveless Hive",
            {"faction": "Hiveless Hive"},
            lambda name, default_text="": {
                "player_faction_description.txt": (
                    "A haven for Hiveless who reject queens and chains."
                ),
                "character_bio.txt": "Drip leads with swagger and ambition.",
            }.get(name, default_text),
            lambda faction_name: f"{faction_name}: fallback",
        )
        self.assertIn("Hiveless Hive", text)
        self.assertIn("reject queens and chains", text)
        self.assertIn("Drip leads", text)
