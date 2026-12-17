"""Synthetic tests for the shared heading rule registry and conflict handling."""
import unittest

from tools.heading_rules import (
    HeadingRule, OUTPUT_VERSION_POLICY, RULE_REGISTRY, inspect_heading_pair,
    policy_for_output_version, registry_summary, rules_for_policy,
    validate_rule_registry,
)


class HeadingRuleRegistryTests(unittest.TestCase):
    def test_registry_is_valid_and_rule_ids_are_unique(self):
        self.assertEqual(validate_rule_registry(), [])
        ids = [rule.rule_id for rule in RULE_REGISTRY]
        self.assertEqual(len(ids), len(set(ids)))

    def test_policies_are_cumulative_and_p2_is_v8_only(self):
        policies = {key: [r.rule_id for r in rules_for_policy(key)]
                    for key in ("v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13")}
        for earlier, later in zip(policies, list(policies)[1:]):
            self.assertTrue(set(policies[earlier]).issubset(policies[later]))
        self.assertNotIn("second_title_p2", policies["v7"])
        self.assertIn("second_title_p2", policies["v8"])
        self.assertNotIn("third_title_no_id", policies["v8"])
        self.assertIn("third_title_no_id", policies["v9"])
        self.assertIn("txtheading_h3_id", policies["v10"])
        self.assertIn("sectitle_h2_id", policies["v11"])
        self.assertIn("copyright_title_h2", policies["v12"])
        self.assertIn("first_title_in_bgcolor_wrapper", policies["v13"])
        self.assertEqual(len(policies["v13"]), len(RULE_REGISTRY))

    def test_output_version_aliases_resolve_to_the_same_policy_registry(self):
        self.assertEqual(policy_for_output_version("v2-headings"), "v3")
        self.assertEqual(policy_for_output_version("v3-headings"), "v3")
        self.assertEqual(policy_for_output_version("v8-headings"), "v8")
        self.assertEqual(policy_for_output_version("v9-headings"), "v9")
        self.assertEqual(policy_for_output_version("v10-headings"), "v10")
        self.assertEqual(policy_for_output_version("v11-headings"), "v11")
        self.assertEqual(policy_for_output_version("v12-headings"), "v12")
        self.assertEqual(policy_for_output_version("v13-headings"), "v13")
        self.assertEqual(set(OUTPUT_VERSION_POLICY), {
            "v2-headings", "v3-headings", "v4-headings", "v5-headings",
            "v6-headings", "v7-headings", "v8-headings", "v9-headings",
            "v10-headings", "v11-headings", "v12-headings", "v13-headings",
        })
        with self.assertRaisesRegex(ValueError, "UNKNOWN_VERSIONED_OUTPUT"):
            policy_for_output_version("v99-headings")

    def test_registry_summary_contains_no_book_specific_content(self):
        summary = registry_summary()
        self.assertEqual(summary["registry_version"], "3")
        self.assertNotIn("chapter_title", str(summary))
        self.assertNotIn("reader_id", str(summary))

    def test_multiple_rules_matching_same_pair_is_a_conflict(self):
        original = RULE_REGISTRY[0]
        duplicate = HeadingRule(
            "synthetic_overlap", "v8", "Synthetic overlapping test rule",
            original.pattern,
        )
        result = inspect_heading_pair(
            "<body><h1>Chapter A</h1><h1>Chapter A</h1></body>",
            catalog_title="Chapter A",
            rules=(original, duplicate),
        )
        self.assertEqual(result["status"], "RULE_CONFLICT")
        self.assertEqual(result["reason_codes"], ["MULTIPLE_RULES_MATCHED"])
        self.assertEqual(result["rule_ids"], ["leading_h1_h1", "synthetic_overlap"])

    def test_unregistered_p2_variant_is_reported_without_guessing(self):
        xhtml = (
            '<body><h1>Chapter A</h1>'
            '<h2 class="p2" id="extra">Chapter A</h2></body>'
        )
        result = inspect_heading_pair(xhtml, catalog_title="Chapter A", policy="v8")
        self.assertEqual(result["status"], "UNRECOGNIZED_PATTERN")
        self.assertEqual(result["unknown_signature"]["source_heading_tag"], "h2")
        self.assertEqual(result["unknown_signature"]["source_heading_classes"], ["p2"])
        self.assertTrue(result["unknown_signature"]["source_heading_has_id"])
        self.assertNotIn("Chapter A", str(result))

    def test_v10_inline_footnote_markup_is_allowed_but_block_markup_is_not(self):
        safe = (
            '<body><h1>Chapter A[8]</h1>'
            '<h3 class="txtheading-1" id="node-1">Chapter A'
            '<a href="#note-8"><sup>[8]</sup></a></h3></body>'
        )
        result = inspect_heading_pair(safe, catalog_title="Chapter A[8]", policy="v11")
        self.assertEqual(result["status"], "MATCHED")
        self.assertEqual(result["rule_id"], "txtheading_h3_id")
        unsafe = (
            '<body><h1>Chapter A</h1>'
            '<h3 class="txtheading-1" id="node-1">'
            '<p>Chapter A</p></h3></body>'
        )
        rejected = inspect_heading_pair(unsafe, catalog_title="Chapter A", policy="v11")
        self.assertEqual(rejected["status"], "UNRECOGNIZED_PATTERN")
        self.assertEqual(rejected["reason_codes"], ["UNSAFE_NESTED_HEADING_MARKUP"])
        self.assertIn("p", rejected["unknown_signature"]["nested_tag_names"])

    def test_v13_bgcolor_wrapper_is_exact_and_requires_three_way_title_match(self):
        source=(
            '<body><h1>Author Bio</h1>\n'
            '<div class="bgColor-3">\n'
            '<h1 class="firstTitle-1" title="Author Bio">Author Bio</h1>'
            '<p>Keep biography content.</p></div></body>'
        )
        previous=inspect_heading_pair(source,catalog_title="Author Bio",policy="v12")
        self.assertEqual(previous["status"],"NO_MATCH")
        result=inspect_heading_pair(source,catalog_title="Author Bio",policy="v13")
        self.assertEqual(result["status"],"MATCHED")
        self.assertEqual(result["rule_id"],"first_title_in_bgcolor_wrapper")
        invalid=[
            source.replace('class="bgColor-3"','class="other"'),
            source.replace('class="firstTitle-1"','class="firstTitle-1 extra"'),
            source.replace('title="Author Bio"','title="Different"'),
            source.replace('>Author Bio</h1><p>Keep','>Short title</h1><p>Keep'),
            source.replace('<div class="bgColor-3">','<p>Intervening</p><div class="bgColor-3">'),
        ]
        for raw in invalid:
            with self.subTest(raw=raw[:100]):
                self.assertNotEqual(
                    inspect_heading_pair(raw,catalog_title="Author Bio",policy="v13")["status"],
                    "MATCHED",
                )

    def test_catalog_mismatch_diagnostics_redact_titles_but_classify_relations(self):
        empty=(
            '<body><h1>Cover</h1><h1 title="Cover"><img src="cover.jpg"/></h1></body>'
        )
        empty_result=inspect_heading_pair(empty,catalog_title="Cover",policy="v13")
        self.assertEqual(empty_result["status"],"CATALOG_TITLE_MISMATCH")
        self.assertTrue(empty_result["mismatch_analysis"]["source_visible_text_empty"])
        self.assertEqual(empty_result["mismatch_analysis"]["source_nested_tag_names"],["img"])
        self.assertNotIn("Cover",str(empty_result))
        short=(
            '<body><h1>Long title ? subtitle</h1>'
            '<h1 class="firstTitle-1" title="Long title ? subtitle">Long title</h1></body>'
        )
        short_result=inspect_heading_pair(short,catalog_title="Long title ? subtitle",policy="v13")
        self.assertTrue(short_result["mismatch_analysis"]["source_is_prefix_of_generated"])
        self.assertIn("SOURCE_HEADING_SHORTER_THAN_CATALOG_TITLE",short_result["reason_codes"])

    def test_no_match_image_page_is_classified_as_content_not_duplicate_heading(self):
        xhtml=(
            '<body><h1>Preface</h1>'
            '<div class="bodyPic"><img src="preface.jpg" alt=""/></div></body>'
        )
        result=inspect_heading_pair(xhtml,catalog_title="Preface",policy="v13")
        self.assertEqual(result["status"],"NO_MATCH")
        self.assertEqual(result["no_match_signature"]["kind"],"LEADING_TITLE_WITH_IMAGE_BLOCK")
        self.assertEqual(result["no_match_signature"]["image_count"],1)
        self.assertFalse(result["no_match_signature"]["image_has_alt_text"])

    def test_unknown_policy_and_rule_id_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "UNKNOWN_HEADING_POLICY"):
            rules_for_policy("v99")
        with self.assertRaisesRegex(ValueError, "UNKNOWN_HEADING_RULE_ID"):
            inspect_heading_pair("<body></body>", catalog_title="x", rule_ids=("unsafe",))


if __name__ == "__main__":
    unittest.main()
