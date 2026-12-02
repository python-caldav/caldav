#!/usr/bin/env python
"""
Unit tests for compatibility_hints module.

Rule: None of the tests in this file should initiate any internet
communication, and there should be no dependencies on a working caldav
server for the tests in this file.
"""

import warnings

import pytest

from caldav import compatibility_hints as ch
from caldav.compatibility_hints import VALID_SUPPORT_LEVELS, FeatureSet, write_delay
from caldav.config import resolve_features as _resolve_features


class TestConfigValidation:
    """Test configuration validation in FeatureSet"""

    def test_invalid_support_level_warns(self) -> None:
        """Invalid support level should emit a warning"""
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            FeatureSet({"save-load.event": {"support": "invalid-level"}})
            assert len(w) == 1
            assert "invalid support level" in str(w[0].message).lower()
            assert "invalid-level" in str(w[0].message)

    def test_valid_support_levels_no_warning(self) -> None:
        """Valid support levels should not emit warnings"""
        for level in VALID_SUPPORT_LEVELS:
            with warnings.catch_warnings(record=True) as w:
                warnings.simplefilter("always")
                FeatureSet({"save-load.event": {"support": level}})
                # Filter to only UserWarnings about support levels
                support_warnings = [x for x in w if "support level" in str(x.message).lower()]
                assert len(support_warnings) == 0, f"Level '{level}' should be valid"

    def test_unknown_feature_warns(self) -> None:
        """Unknown feature name should emit a warning"""
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            FeatureSet({"typo-feature-name": {"support": "full"}})
            assert len(w) == 1
            assert "unknown feature" in str(w[0].message).lower()
            assert "typo-feature-name" in str(w[0].message)

    def test_known_feature_no_warning(self) -> None:
        """Known feature names should not emit warnings"""
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            FeatureSet({"save-load.event": {"support": "full"}})
            # Filter to only UserWarnings about unknown features
            unknown_warnings = [x for x in w if "unknown feature" in str(x.message).lower()]
            assert len(unknown_warnings) == 0

    def test_boolean_shortcut_no_warning(self) -> None:
        """Boolean shortcuts (True/False) should not emit warnings"""
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            FeatureSet({"save-load.event": True})
            FeatureSet({"save-load.todo": False})
            # Filter to only UserWarnings about support levels
            support_warnings = [x for x in w if "support level" in str(x.message).lower()]
            assert len(support_warnings) == 0

    def test_string_shortcut_validates(self) -> None:
        """String shortcuts should also be validated"""
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            FeatureSet({"save-load.event": "bad-value"})
            assert len(w) == 1
            assert "invalid support level" in str(w[0].message).lower()


class TestFeatureSetCollapse:
    """Test the collapse method which consolidates subfeatures into parent features"""

    def test_collapse_all_subfeatures_same_value(self) -> None:
        """When all subfeatures have the same value, they should collapse into parent"""
        fs = FeatureSet()

        # Use search.recurrences.expanded which has multiple subfeatures: event, todo, exception
        fs._server_features = {
            "search.recurrences.expanded.event": {"support": "unsupported"},
            "search.recurrences.expanded.todo": {"support": "unsupported"},
            "search.recurrences.expanded.exception": {"support": "unsupported"},
        }

        fs.collapse()

        # All subfeatures should be removed and parent should have the value
        assert "search.recurrences.expanded.event" not in fs._server_features
        assert "search.recurrences.expanded.todo" not in fs._server_features
        assert "search.recurrences.expanded.exception" not in fs._server_features
        assert "search.recurrences.expanded" in fs._server_features
        assert fs._server_features["search.recurrences.expanded"] == {"support": "unsupported"}

    def test_collapse_different_values_no_collapse(self) -> None:
        """When subfeatures have different values, they should NOT collapse"""
        fs = FeatureSet()

        # Set subfeatures to different values
        fs._server_features = {
            "search.text.case-sensitive": {"support": "full"},
            "search.text.case-insensitive": {"support": "unsupported"},
            "search.text.substring": {"support": "unsupported"},
        }

        fs.collapse()

        # Subfeatures should remain, parent should not be created
        assert "search.text.case-sensitive" in fs._server_features
        assert "search.text.case-insensitive" in fs._server_features
        assert "search.text.substring" in fs._server_features
        assert "search.text" not in fs._server_features

    def test_collapse_missing_subfeature_no_collapse(self) -> None:
        """When not all subfeatures are present, should NOT collapse"""
        fs = FeatureSet()

        # Only set some subfeatures
        fs._server_features = {
            "search.text.case-sensitive": {"support": "unsupported"},
            "search.text.case-insensitive": {"support": "unsupported"},
            # Missing search.text.substring
        }

        fs.collapse()

        # Subfeatures should remain since not all are present
        assert "search.text.case-sensitive" in fs._server_features
        assert "search.text.case-insensitive" in fs._server_features
        assert "search.text" not in fs._server_features

    def test_collapse_nested_features(self) -> None:
        """Collapse should work with nested features, processing deepest first"""
        fs = FeatureSet()

        # Set up nested features - all principal-search.by-name subfeatures the same
        fs._server_features = {
            "principal-search.by-name.self": {"support": "unsupported"},
        }

        fs.collapse()

        # Since there's only one subfeature, it should collapse if parent allows it
        # Check the actual behavior based on the feature definition
        # This depends on whether principal-search.by-name has other subfeatures defined

    def test_collapse_with_behaviour_field(self) -> None:
        """Collapse should work with features that have behaviour field"""
        fs = FeatureSet()

        fs._server_features = {
            "save.duplicate-uid.cross-calendar": {
                "support": "unsupported",
                "behaviour": "silently-ignored",
            },
        }

        # Since there's only one subfeature under save.duplicate-uid,
        # check if it attempts to collapse
        fs.collapse()

        # The feature should remain as is (single subfeature shouldn't collapse)

    def test_collapse_multiple_levels(self) -> None:
        """Test collapse with multiple nesting levels"""
        fs = FeatureSet()

        # Hypothetical multi-level feature structure
        # (using search.recurrences as example which has multiple subfeatures)
        fs._server_features = {
            "search.recurrences.expanded.event": {"support": "full"},
            "search.recurrences.expanded.todo": {"support": "full"},
            "search.recurrences.expanded.exception": {"support": "full"},
        }

        fs.collapse()

        # All search.recurrences.expanded.* should collapse to search.recurrences.expanded
        assert "search.recurrences.expanded.event" not in fs._server_features
        assert "search.recurrences.expanded.todo" not in fs._server_features
        assert "search.recurrences.expanded.exception" not in fs._server_features
        assert "search.recurrences.expanded" in fs._server_features
        assert fs._server_features["search.recurrences.expanded"] == {"support": "full"}

    def test_collapse_parent_already_exists(self) -> None:
        """When parent already has a value, subfeatures shouldn't collapse if different"""
        fs = FeatureSet()

        fs._server_features = {
            "search.text": {"support": "fragile"},
            "search.text.case-sensitive": {"support": "unsupported"},
            "search.text.case-insensitive": {"support": "unsupported"},
            "search.text.substring": {"support": "unsupported"},
        }

        fs.collapse()

        # Parent has different value, so subfeatures should not collapse
        assert "search.text.case-sensitive" in fs._server_features
        assert "search.text.case-insensitive" in fs._server_features
        assert "search.text.substring" in fs._server_features
        assert fs._server_features["search.text"] == {"support": "fragile"}

    def test_collapse_parent_exists_same_value(self) -> None:
        """When parent exists with same value as subfeatures, should still collapse.

        Uses a genuine *grouping* parent (principal-search.by-name has no
        explicit default); independent parents such as sync-token are
        intentionally never collapsed (see
        test_collapse_independent_parent_not_collapsed).  by-name's parent
        principal-search has a second, unset child (list-all), so the collapse
        does not cascade further up.
        """
        fs = FeatureSet()

        fs._server_features = {
            "principal-search.by-name": {"support": "unsupported"},
            "principal-search.by-name.self": {"support": "unsupported"},
        }

        fs.collapse()

        # All have same value, so subfeature should be removed
        assert "principal-search.by-name.self" not in fs._server_features
        assert fs._server_features["principal-search.by-name"] == {"support": "unsupported"}

    def test_collapse_empty_featureset(self) -> None:
        """Collapse should handle empty featureset without errors"""
        fs = FeatureSet()
        fs._server_features = {}

        fs.collapse()

        assert fs._server_features == {}

    def test_collapse_no_parent_features(self) -> None:
        """When features have no dots (no parent), collapse should do nothing"""
        fs = FeatureSet()
        fs._server_features = {
            "sync-token": {"support": "full"},
        }

        fs.collapse()

        # Should remain unchanged
        assert fs._server_features == {"sync-token": {"support": "full"}}

    def test_collapse_single_subfeature(self) -> None:
        """Single subfeature should collapse since a grouping parent derives from children"""
        fs = FeatureSet()

        # principal-search.by-name (a grouping node) only has one subfeature: self
        fs._server_features = {
            "principal-search.by-name.self": {"support": "unsupported"},
        }

        fs.collapse()

        # Parent status is derived from the single child, so collapse is valid
        assert "principal-search.by-name" in fs._server_features
        assert "principal-search.by-name.self" not in fs._server_features

    def test_collapse_with_complex_dict_values(self) -> None:
        """Collapse should handle complex dictionary values"""
        fs = FeatureSet()

        complex_value = {
            "support": "fragile",
            "behaviour": "inconsistent",
            "extra": "metadata",
        }

        fs._server_features = {
            "principal-search.by-name": complex_value.copy(),
            "principal-search.by-name.self": complex_value.copy(),
        }

        fs.collapse()

        # Both have same value, should collapse
        assert "principal-search.by-name.self" not in fs._server_features
        assert fs._server_features["principal-search.by-name"] == complex_value

    def test_collapse_principal_search_real_scenario(self) -> None:
        """Test user's real scenario: principal-search subfeatures with same value should collapse"""
        fs = FeatureSet()

        # Real scenario from user: both principal-search subfeatures have same unsupported value
        fs._server_features = {
            "get-current-user-principal": {"support": "full"},
            "principal-search.by-name": {
                "support": "unsupported",
                "behaviour": "Search by name failed: AuthorizationError at 'http://localhost:8802/dav/calendars/user/user1', reason Forbidden",
            },
            "principal-search.list-all": {
                "support": "unsupported",
                "behaviour": "List all principals failed: AuthorizationError at 'http://localhost:8802/dav/calendars/user/user1', reason Forbidden",
            },
        }

        fs.collapse()

        # Both principal-search subfeatures should collapse,
        # even if the behaviour message is different.
        assert "principal-search.list-all" not in fs._server_features
        assert "principal-search" in fs._server_features

    def test_collapse_independent_parent_not_collapsed(self) -> None:
        """An independent parent (one with its own explicit default) is never
        folded away by its children.

        sync-token carries a default, so even when its only child
        sync-token.delete is unsupported the parent keeps its own (separately
        probed) status: the two represent distinct capabilities and must not be
        conflated.
        """
        fs = FeatureSet()
        fs._server_features = {
            "sync-token": {"support": "full"},
            "sync-token.delete": {"support": "unsupported"},
        }

        fs.collapse()

        assert fs._server_features["sync-token"] == {"support": "full"}
        assert fs._server_features["sync-token.delete"] == {"support": "unsupported"}

    def test_collapse_does_not_alter_independent_sibling(self) -> None:
        """collapse() must be lossless w.r.t. is_supported() for *every*
        subfeature, including independent siblings.

        Regression for the save.duplicate-event compatibility-test breakage:
        only save.duplicate-uid.cross-calendar was declared (ungraceful).  The
        grouping chain duplicate-uid -> save would have collapsed into an
        explicit save=ungraceful, which the independent sibling
        save.duplicate-event (own default "full") then inherited - flipping it
        from "full" to "ungraceful".  collapse() must not fold up to a parent
        that has an independent child whose resolution would change.
        """
        fs = FeatureSet({"save.duplicate-uid.cross-calendar": {"support": "ungraceful"}})

        before = fs.is_supported("save.duplicate-event", return_type=str)
        assert before == "full"

        fs.collapse()

        after = fs.is_supported("save.duplicate-event", return_type=str)
        assert after == "full", (
            f"collapse() changed save.duplicate-event from {before!r} to {after!r}"
        )
        # The genuine observation is preserved either way.
        assert fs.is_supported("save.duplicate-uid.cross-calendar", return_type=str) == "ungraceful"


class TestImplicitDerivation:
    """Test is_supported() implicit derivation: parent→child, child→parent, explicit defaults.

    Covers:
    - Children without explicit defaults derive the parent value.
    - Parent set explicitly propagates down to unset children.
    - Features with explicit defaults ignore subfeature derivation.
    - Partial/incomplete child sets fall through to the feature's default.
    """

    ## TODO: the tests covering "all children" may need to be
    ## protected against future additions in compatibility_hints.py

    @pytest.mark.parametrize(
        "scenario, config, query, expected_support",
        [
            (
                "group_parent_unknown_gives_unknown_child",
                {
                    "save-load": {"support": "unknown"},
                },
                "save-load.event",
                "unknown",
            ),
            (
                "real_parent_unknown_gives_unknown_child",
                {
                    "scheduling": {"support": "unknown"},
                },
                "scheduling.freebusy-query",
                "unknown",
            ),
            (
                "all_children_unsupported",
                {
                    "search.recurrences.expanded": {"support": "unsupported"},
                    "search.recurrences.includes-implicit": {"support": "unsupported"},
                },
                "search.recurrences",
                "unsupported",
            ),
            (
                "parent_unsupported",
                {
                    "save-load": {"support": "unsupported"},
                },
                "save-load.event",
                "unsupported",
            ),
            (
                "parent_with_explicit_default_unsupported",
                {
                    "create-calendar": {"support": "unsupported"},
                },
                "create-calendar.auto",
                "unsupported",
            ),
            (
                "all_children_supported",
                {
                    "search.recurrences.expanded": {"support": "full"},
                    "search.recurrences.includes-implicit": {"support": "full"},
                },
                "search.recurrences",
                "full",
            ),
            (
                "mixed_children",
                {
                    "search.recurrences.expanded": {"support": "unsupported"},
                    "search.recurrences.includes-implicit": {"support": "full"},
                },
                "search.recurrences",
                "unknown",
            ),
            (
                "partial_one_child_unsupported_falls_to_default",
                {
                    "search.recurrences.expanded": {"support": "unsupported"},
                },
                "search.recurrences",
                "full",  # default - partial negative info is inconclusive
            ),
            (
                "partial_one_child_supported",
                {
                    "search.recurrences.includes-implicit": {"support": "full"},
                },
                "search.recurrences",
                "full",  # any positive support → derive as supported
            ),
            (
                ## Earlier logic had it that if a node has only one child, the parent should not be affected by the child, but if there are more children and all are unsupported, the parent is automatically flipped to unsupported.  However, this special case logic should have been rendered obsolete by the new logic that every node having an explicit default is considered independent
                "independent_feature_always_trumps",
                {
                    "save-load.mutable.attendee-partstat": {"support": "unsupported"},
                    "save-load.mutable.if-match-optional": {"support": "unsupported"},
                },
                "save-load.mutable",
                "full",
            ),
            (
                "gmx_partial_unsupported_query_unset_sibling_child",
                {
                    "search.recurrences.expanded": {"support": "unsupported"},
                },
                "search.recurrences.includes-implicit.todo",
                "full",  # should NOT inherit unsupported from sibling
            ),
            (
                "parent_explicit_overrides_children",
                {
                    "search.recurrences": {"support": "fragile"},
                },
                "search.recurrences.includes-implicit.todo",
                "fragile",
            ),
            (
                "child_explicit_overrides_parent",
                {
                    "search.recurrences": {"support": "unsupported"},
                    "search.recurrences.includes-implicit.todo": {"support": "full"},
                },
                "search.recurrences.includes-implicit.todo",
                "full",
            ),
            (
                "mixed_children_incomplete_unset_sibling_falls_to_default",
                {
                    "save-load.todo": {"support": "full"},
                    "save-load.journal": {"support": "unsupported"},
                },
                "save-load.event",
                "full",  # incomplete set: cannot derive anything about unset siblings
            ),
            (
                "explicit_default_overrides_children",
                {
                    "create-calendar.auto": {"support": "unsupported"},
                    "create-calendar.set-displayname": {"support": "unsupported"},
                },
                "create-calendar",
                "full",  # this feature does not depend on the sub-features
            ),
            (
                "partial_mixed_children_query_parent_falls_to_default",
                {
                    "search.text.case-sensitive": {"support": "unsupported"},
                    "search.text.case-insensitive": {"support": "full"},
                },
                "search.text",
                "full",  # partial+mixed: cannot conclude unsupported; default applies
            ),
            (
                ## Regression: setting a sibling child (search.text=full) caused
                ## _derive_from_subfeatures on the grandparent "search" to return
                ## full, which then bled into independent sibling features that have
                ## their own explicit default.  search.time-range.comp-type-optional
                ## has default=unsupported and must not be overridden by a derived
                ## (not explicitly set) ancestor status.
                "derived_parent_does_not_bleed_into_independent_sibling",
                {
                    "search.text": {"support": "full"},
                },
                "search.time-range.comp-type-optional",
                "unsupported",  # own explicit default, must not inherit derived "full" from ancestor
            ),
        ],
        ids=lambda x: x if isinstance(x, str) and "_" in x else "",
    )
    def test_derivation_matrix(
        self,
        scenario: str,
        config: dict,
        query: str,
        expected_support: str,
    ) -> None:
        fs = FeatureSet(config)
        result = fs.is_supported(query, return_type=str)
        assert result == expected_support, (
            f"Scenario '{scenario}': querying '{query}' with config {config} "
            f"expected '{expected_support}', got '{result}'"
        )


class TestResolveFeatures:
    """Test _resolve_features base+override resolution."""

    def test_none_returns_none(self) -> None:
        assert _resolve_features(None) is None

    def test_string_resolves_profile(self) -> None:
        result = _resolve_features("synology")
        assert result == ch.synology
        # deepcopy ensures the caller cannot mutate the shared profile
        assert result is not ch.synology

    def test_string_with_prefix(self) -> None:
        result = _resolve_features("compatibility_hints.synology")
        assert result == ch.synology
        assert result is not ch.synology

    def test_dict_without_base_passes_through(self) -> None:
        features = {"search.text": {"support": "unsupported"}}
        result = _resolve_features(features)
        assert result is features

    def test_base_with_overrides(self) -> None:
        original_sync_token = ch.synology.get("sync-token")
        features = {
            "base": "synology",
            "sync-token": "full",
            "search.text.substring": {"support": "unsupported"},
        }
        result = _resolve_features(features)
        # Should have the overrides
        assert result["sync-token"] == "full"
        assert result["search.text.substring"] == {"support": "unsupported"}
        # Should still have base features.  Asserted over the whole base dict
        # rather than one hand-picked key, so that re-probing a server and
        # dropping a key from its profile cannot break this test again.
        for key, value in ch.synology.items():
            if key not in features:
                assert result[key] == value
        # Should not have modified the original synology dict
        assert ch.synology.get("sync-token") == original_sync_token
        assert "search.text.substring" not in ch.synology
        # Should not contain the "base" key
        assert "base" not in result

    def test_base_with_prefix(self) -> None:
        result = _resolve_features(
            {
                "base": "compatibility_hints.synology",
                "sync-token": "full",
            }
        )
        assert result["sync-token"] == "full"
        # Original base feature should be overridden
        assert result["sync-token"] != "fragile"


class TestRenamedProfiles:
    """Renamed hint profiles must fail with an explanation, not AttributeError.

    The profile names are user-facing - they can appear as ``features:`` or
    ``base:`` in a caller's own config - so renaming one has to say what it was
    renamed to and why, rather than blowing up inside ``getattr``.
    """

    def test_bedework_profile_was_version_stamped(self) -> None:
        assert hasattr(ch, "bedework_3_10_3")
        assert not hasattr(ch, "bedework")

    def test_bare_renamed_name_explains_itself(self) -> None:
        with pytest.raises(ValueError) as exc_info:
            _resolve_features("bedework")
        message = str(exc_info.value)
        assert "bedework_3_10_3" in message
        assert "bedework_5_0_0" in message
        assert "3.10.3" in message

    def test_prefixed_renamed_name_explains_itself(self) -> None:
        with pytest.raises(ValueError) as exc_info:
            _resolve_features("compatibility_hints.bedework")
        assert "bedework_3_10_3" in str(exc_info.value)

    def test_renamed_name_as_base_explains_itself(self) -> None:
        with pytest.raises(ValueError) as exc_info:
            _resolve_features({"base": "bedework", "sync-token": "full"})
        assert "bedework_3_10_3" in str(exc_info.value)

    def test_new_name_resolves(self) -> None:
        result = _resolve_features("bedework_3_10_3")
        assert result == ch.bedework_3_10_3
        assert result is not ch.bedework_3_10_3

    def test_zimbra_profile_was_version_stamped(self) -> None:
        assert hasattr(ch, "zimbra_8_8")
        assert hasattr(ch, "zimbra_10_1")
        assert "zimbra" not in vars(ch)

    def test_deprecated_zimbra_name_still_resolves(self) -> None:
        """A config naming the old profile gets a FutureWarning: a
        DeprecationWarning raised inside caldav.config is hidden by Python's
        default filters, so the user would never be told to update it."""
        for name in ("zimbra", "compatibility_hints.zimbra"):
            with pytest.warns(FutureWarning, match="zimbra_10_1"):
                assert _resolve_features(name) == ch.zimbra_8_8
        with pytest.warns(FutureWarning, match="zimbra_8_8"):
            result = _resolve_features({"base": "zimbra", "sync-token": "full"})
        assert result["sync-token"] == "full"

    def test_deprecated_zimbra_attribute_still_resolves(self) -> None:
        with pytest.warns(DeprecationWarning, match="zimbra_8_8"):
            assert ch.zimbra is ch.zimbra_8_8
        with pytest.warns(DeprecationWarning, match="zimbra_8_8"):
            from caldav.compatibility_hints import zimbra
        assert zimbra is ch.zimbra_8_8
        with pytest.raises(AttributeError):
            ch.no_such_profile  # noqa: B018

    def test_zimbra_10_1_refuses_a_taken_uid_with_412(self) -> None:
        assert ch.zimbra_10_1["save.no-uid-conflict"]["status"] == 412
        assert ch.zimbra_8_8["save.no-uid-conflict"] == {"support": "full"}
        assert ch.zimbra_10_1["save-load.stable-url"] == ch.zimbra_8_8["save-load.stable-url"]

    def test_stalwart_profile_was_version_stamped(self) -> None:
        assert hasattr(ch, "stalwart_0_16")
        assert hasattr(ch, "stalwart_1_1")
        assert "stalwart" not in vars(ch)

    def test_deprecated_stalwart_name_still_resolves(self) -> None:
        for name in ("stalwart", "compatibility_hints.stalwart"):
            with pytest.warns(FutureWarning, match="stalwart_1_1"):
                assert _resolve_features(name) == ch.stalwart_0_16
        with pytest.warns(DeprecationWarning, match="stalwart_0_16"):
            assert ch.stalwart is ch.stalwart_0_16

    def test_stalwart_1_1_differs_from_0_16(self) -> None:
        old = FeatureSet(ch.stalwart_0_16)
        new = FeatureSet(ch.stalwart_1_1)
        for feature, before, after in [
            ("supported-components.honoured", "broken", "full"),
            ("search.text.comp-type-optional", "full", "unsupported"),
            ("sync-token.limit.initial-sync", "broken", "full"),
            ("search.time-range.alarm", "unsupported", "full"),
        ]:
            assert old.is_supported(feature, str) == before, feature
            assert new.is_supported(feature, str) == after, feature

    def test_unknown_profile_names_the_offender(self) -> None:
        with pytest.raises(ValueError) as exc_info:
            _resolve_features("no_such_server")
        assert "no_such_server" in str(exc_info.value)


class TestFeatureSetCompare:
    """Test FeatureSet.compare(): declared (expected) vs observed feature sets."""

    def test_matching_sets_no_mismatch(self) -> None:
        expected = FeatureSet({"search.comp-type": {"support": "unsupported"}})
        observed = FeatureSet()
        observed.set_feature("search.comp-type", "unsupported")
        assert expected.compare(observed) == []

    def test_subfeature_observed_default_conflicts_with_inherited_unsupported(
        self,
    ) -> None:
        """Regression for the Infomaniak ``search.comp-type.optional`` blind spot.

        The parent ``search.comp-type`` is declared ``unsupported``, so the child
        ``search.comp-type.optional`` inherits ``unsupported``.  The server is
        observed to *support* the child (``full``) - but ``full`` happens to be
        the child's implicit default, so it is dropped from the compacted
        observed dict.  The mismatch must still be reported (it previously
        slipped through because the feature was in neither compacted dict).
        """
        expected = FeatureSet({"search.comp-type": {"support": "unsupported"}})
        observed = FeatureSet()
        observed.set_feature("search.comp-type", "unsupported")
        observed.set_feature("search.comp-type.optional")  # -> {"support": "full"}

        mismatches = expected.compare(observed)

        by_feature = {m["feature"]: m for m in mismatches}
        assert "search.comp-type.optional" in by_feature
        assert by_feature["search.comp-type.optional"]["expected"] == "unsupported"
        assert by_feature["search.comp-type.optional"]["observed"] == "full"

    def test_unprobed_declared_feature_is_not_flagged(self) -> None:
        """A feature declared unsupported but never probed by the tester must not
        be reported - we have no observation to contradict it."""
        expected = FeatureSet({"search.comp-type": {"support": "unsupported"}})
        observed = FeatureSet()  # tester probed nothing
        assert expected.compare(observed) == []

    def test_fragile_and_unknown_are_ignored(self) -> None:
        expected = FeatureSet({"search.comp-type": {"support": "unsupported"}})
        observed = FeatureSet()
        observed.set_feature("search.comp-type", "fragile")
        assert expected.compare(observed) == []


class TestNonExistingRaisesNotFound:
    """``non-existing-raises-not-found.object`` and ``.collection``, siblings.

    Robur is the reason the split exists: it answers 403 for *everything* that
    does not exist below ``/calendars/``, object and collection alike, but
    ``CalendarObjectResource.load()`` retries a failed GET as a
    calendar-multiget REPORT against the (existing) parent collection, where
    Robur reports the missing href with an inner 404.  So an object lookup does
    end in ``NotFoundError`` while a collection lookup ends in
    ``AuthorizationError``.  Neither answer can be derived from the other,
    which is why they are siblings under a grouping parent rather than parent
    and child.

    The object level is a ``quirk`` rather than ``full``: the caller gets the
    exception it expects, so nothing downstream has to care, but the server did
    not answer 404 and the profile must not claim it did.
    """

    def test_both_subfeatures_exist(self) -> None:
        assert "non-existing-raises-not-found.object" in FeatureSet.FEATURES
        assert "non-existing-raises-not-found.collection" in FeatureSet.FEATURES

    def test_the_parent_is_a_grouping_node_with_no_default(self) -> None:
        """It decides nothing on its own; the siblings carry the observations."""
        assert "default" not in FeatureSet.FEATURES["non-existing-raises-not-found"]

    def test_each_sibling_has_its_own_default(self) -> None:
        for name in ("object", "collection"):
            assert "default" in FeatureSet.FEATURES[f"non-existing-raises-not-found.{name}"]
            assert FeatureSet().is_supported(f"non-existing-raises-not-found.{name}")

    def test_neither_sibling_drags_the_other_down(self) -> None:
        """The point of the split: two observations, independently declarable."""
        obj = FeatureSet({"non-existing-raises-not-found.object": {"support": "unsupported"}})
        assert not obj.is_supported("non-existing-raises-not-found.object")
        assert obj.is_supported("non-existing-raises-not-found.collection")

        coll = FeatureSet({"non-existing-raises-not-found.collection": {"support": "unsupported"}})
        assert coll.is_supported("non-existing-raises-not-found.object")
        assert not coll.is_supported("non-existing-raises-not-found.collection")

    def test_declaring_the_parent_claims_both(self) -> None:
        """The ancestor walk reaches both siblings, so a profile declaring the
        grouping node claims to have observed both - honest only when that is
        true, which is why profiles declare the sibling instead."""
        both = FeatureSet({"non-existing-raises-not-found": {"support": "unsupported"}})
        assert not both.is_supported("non-existing-raises-not-found.object")
        assert not both.is_supported("non-existing-raises-not-found.collection")

    def test_robur_declares_the_split(self) -> None:
        features = FeatureSet(_resolve_features("robur"))
        assert features.is_supported("non-existing-raises-not-found.object", str) == "quirk"
        assert (
            features.is_supported("non-existing-raises-not-found.collection", str) == "unsupported"
        )

    def test_the_quirk_still_counts_as_supported(self) -> None:
        """A quirk is True to every caller asking the boolean question, so
        declaring Robur's object lookup as one changes no library behaviour -
        it only stops the profile from claiming a 404 the server never sends.
        """
        features = FeatureSet(_resolve_features("robur"))
        assert features.is_supported("non-existing-raises-not-found.object")

    def test_the_quirk_carries_its_behaviour(self) -> None:
        """The support level is a severity; what the server actually does
        belongs in `behaviour`."""
        features = FeatureSet(_resolve_features("robur"))
        behaviour = features.is_supported("non-existing-raises-not-found.object", dict)["behaviour"]
        assert "AuthorizationError" in behaviour
        assert "multiget" in behaviour

    def test_the_split_is_still_compared(self) -> None:
        """Unlike the ``fragile`` it replaces, the split stays observable: a
        server that starts answering 404 for collections is reported."""
        declared = FeatureSet(_resolve_features("robur"))
        observed = FeatureSet()
        observed.set_feature("non-existing-raises-not-found.object", "quirk")
        observed.set_feature("non-existing-raises-not-found.collection", "unsupported")
        assert declared.compare(observed) == []

        improved = FeatureSet()
        improved.set_feature("non-existing-raises-not-found.object", "quirk")
        improved.set_feature("non-existing-raises-not-found.collection")
        mismatches = {m["feature"]: m for m in declared.compare(improved)}
        assert "non-existing-raises-not-found.collection" in mismatches

    def test_a_server_that_starts_answering_404_is_reported(self) -> None:
        """The quirk is observable too: if Robur ever answers 404 on the object
        URL itself, the checker reports 'full' and the declaration is stale."""
        declared = FeatureSet(_resolve_features("robur"))
        observed = FeatureSet()
        observed.set_feature("non-existing-raises-not-found.object")
        observed.set_feature("non-existing-raises-not-found.collection", "unsupported")
        mismatches = {m["feature"]: m for m in declared.compare(observed)}
        assert "non-existing-raises-not-found.object" in mismatches


class TestCalendarColor:
    """``calendar-color`` is set with a hex value; ``calendar-color.name`` with a colour name.

    Up to 3.5.0, ``calendar-color`` meant a colour name and
    ``calendar-color.hex`` a hex value.
    """

    def test_name_is_fragile_by_default(self) -> None:
        assert FeatureSet({}).is_supported("calendar-color.name", str) == "fragile"

    def test_name_follows_an_explicit_parent(self) -> None:
        features = FeatureSet({"calendar-color": {"support": "unsupported"}})
        assert features.is_supported("calendar-color.name", str) == "unsupported"

    def test_hex_is_a_deprecated_alias(self) -> None:
        """A 3.5.0 configuration keeps its meaning: hex to the parent, names to the child."""
        with pytest.warns(DeprecationWarning, match="calendar-color.name"):
            features = FeatureSet(
                {
                    "calendar-color": {"support": "unsupported"},
                    "calendar-color.hex": {"support": "full"},
                }
            )
        assert features.is_supported("calendar-color", str) == "full"
        assert features.is_supported("calendar-color.name", str) == "unsupported"
        assert "calendar-color.hex" not in features.dotted_feature_set_list()

    def test_hex_alone(self) -> None:
        with pytest.warns(DeprecationWarning):
            features = FeatureSet({"calendar-color.hex": {"support": "unsupported"}})
        assert features.is_supported("calendar-color", str) == "unsupported"

    def test_hex_warning_points_at_the_caller(self) -> None:
        with warnings.catch_warnings(record=True) as rec:
            warnings.simplefilter("always")
            FeatureSet({}).copy_feature_set({"calendar-color.hex": {"support": "full"}})
        [warning] = [w for w in rec if "calendar-color.name" in str(w.message)]
        assert warning.filename == __file__


class TestSynchronousWrite:
    """``synchronous-write``: is a change observable once the server said 200?

    Formerly the ``write-delay`` server-peculiarity, which could be neither
    supported nor unsupported.  Turned around it is a server-feature, and the
    `delay` a client sleeps after every write is read off it by
    :func:`write_delay`.
    """

    def test_writes_are_synchronous_by_default(self) -> None:
        features = FeatureSet()
        assert features.is_supported("synchronous-write")
        assert write_delay(features) == 0
        assert write_delay(None) == 0

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ({"support": "unsupported", "delay": 16}, 16),
            ## async, but fast enough to be hard to observe - still worth a nap
            ({"support": "fragile", "delay": 1}, 1),
            ## asynchronous, but nobody has said how long to wait
            ({"support": "unsupported"}, 0),
            ## a delay on a synchronous server is a contradiction; do not sleep
            ({"support": "full", "delay": 16}, 0),
        ],
    )
    def test_write_delay(self, value: dict, expected: int) -> None:
        features = FeatureSet({"synchronous-write": value})
        assert write_delay(features) == expected

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ({"behaviour": "delay", "delay": 3}, {"support": "unsupported", "delay": 3}),
            ({"behaviour": "normal"}, {"support": "full"}),
        ],
    )
    def test_write_delay_is_a_deprecated_alias(self, old: dict, new: dict) -> None:
        """``write-delay`` shipped in 3.3.0, so configurations carrying it keep working."""
        with pytest.warns(DeprecationWarning, match="synchronous-write"):
            features = FeatureSet({"write-delay": old})
        assert features.is_supported("synchronous-write", dict) == new
        assert "write-delay" not in features.dotted_feature_set_list()

    @pytest.mark.parametrize("method", [None, "copy_feature_set", "copyFeatureSet", "set_feature"])
    def test_write_delay_warning_points_at_the_caller(self, method: str | None) -> None:
        old = {"behaviour": "normal"}
        fs = FeatureSet({})
        with warnings.catch_warnings(record=True) as rec:
            warnings.simplefilter("always")
            if method is None:
                FeatureSet({"write-delay": old})
            elif method == "set_feature":
                fs.set_feature("write-delay", old)
            else:
                getattr(fs, method)({"write-delay": old})
        [warning] = [w for w in rec if "synchronous-write" in str(w.message)]
        assert warning.filename == __file__

    @pytest.mark.parametrize(("profile", "delay"), [("bedework_5_0_0", 1)])
    def test_profiles(self, profile: str, delay: int) -> None:
        features = FeatureSet(_resolve_features(profile))
        assert not features.is_supported("synchronous-write")
        assert write_delay(features) >= delay

    def test_is_compared(self) -> None:
        """A server-feature the tester measures, unlike the peculiarity it replaces."""
        declared = FeatureSet({"synchronous-write": {"support": "unsupported", "delay": 3}})
        observed = FeatureSet()
        observed.set_feature("synchronous-write", {"support": "full", "save-load-delay": 0})
        assert [m["feature"] for m in declared.compare(observed)] == ["synchronous-write"]

    def test_fragile_is_not_compared(self) -> None:
        """Too fast to observe reliably - a single run reading 'full' is no news."""
        declared = FeatureSet({"synchronous-write": {"support": "fragile", "delay": 1}})
        observed = FeatureSet()
        observed.set_feature("synchronous-write", {"support": "full", "save-load-delay": 0})
        assert declared.compare(observed) == []


def _profiles() -> dict[str, dict]:
    from caldav import compatibility_hints

    return {
        name: profile
        for name, profile in vars(compatibility_hints).items()
        if isinstance(profile, dict) and not name.startswith("_") and name.islower()
    }


class TestSupportedComponents:
    """``supported-components``: the CALDAV:supported-calendar-component-set property.

    A grouping node, like ``auth``: its children ask separate questions that
    cannot be derived from each other, so it carries no verdict of its own.
    Up to 3.6.0 the property's existence was ``get-supported-components``.
    """

    def test_the_grouping_node_has_no_default(self) -> None:
        assert "supported-components" in FeatureSet.FEATURES
        assert "default" not in FeatureSet.FEATURES["supported-components"]

    def test_no_profile_hints_the_grouping_node(self) -> None:
        """A hint on it would reach every child through the ancestor walk."""
        for name, profile in _profiles().items():
            assert "supported-components" not in profile, name

    def test_property_exists_defaults_to_full(self) -> None:
        assert FeatureSet.FEATURES["supported-components.property-exists"]["default"] == {
            "support": "full"
        }
        assert FeatureSet().is_supported("supported-components.property-exists")

    def test_the_old_name_is_gone(self) -> None:
        assert "get-supported-components" not in FeatureSet.FEATURES

    def test_an_absent_property_leaves_the_grouping_node_alone(self) -> None:
        features = FeatureSet({"supported-components.property-exists": {"support": "unsupported"}})
        assert features.is_supported("supported-components")

    @pytest.mark.parametrize("value", [{"support": "unsupported"}, "unsupported"])
    def test_the_old_name_is_a_deprecated_alias(self, value: dict | str) -> None:
        """``get-supported-components`` shipped in 3.2.0, so configurations carrying it keep working."""
        with pytest.warns(DeprecationWarning, match="supported-components.property-exists"):
            features = FeatureSet({"get-supported-components": value})
        assert features.is_supported("supported-components.property-exists", str) == "unsupported"
        assert "get-supported-components" not in features.dotted_feature_set_list()

    @pytest.mark.parametrize("method", [None, "copy_feature_set", "copyFeatureSet", "set_feature"])
    def test_the_old_name_warning_points_at_the_caller(self, method: str | None) -> None:
        old = {"support": "unsupported"}
        fs = FeatureSet({})
        with warnings.catch_warnings(record=True) as rec:
            warnings.simplefilter("always")
            if method is None:
                fs = FeatureSet({"get-supported-components": old})
            elif method == "set_feature":
                fs.set_feature("get-supported-components", "unsupported")
            else:
                getattr(fs, method)({"get-supported-components": old})
        [warning] = [w for w in rec if "supported-components.property-exists" in str(w.message)]
        assert warning.filename == __file__
        assert fs.is_supported("supported-components.property-exists", str) == "unsupported"

    @pytest.mark.parametrize("value", [False, True, {"support": "unsupported"}])
    def test_set_feature_with_the_old_name_and_a_bool_or_dict(self, value: bool | dict) -> None:
        """3.6.0 code calling ``set_feature('get-supported-components', False)`` gets a warning, not an AssertionError."""
        fs = FeatureSet({})
        with warnings.catch_warnings(record=True) as rec:
            warnings.simplefilter("always")
            fs.set_feature("get-supported-components", value)
        [warning] = [w for w in rec if "supported-components.property-exists" in str(w.message)]
        assert warning.filename == __file__
        expected = "full" if value is True else "unsupported"
        assert fs.is_supported("supported-components.property-exists", str) == expected

    def test_is_supported_with_the_old_name(self) -> None:
        fs = FeatureSet({"supported-components.property-exists": {"support": "unsupported"}})
        with warnings.catch_warnings(record=True) as rec:
            warnings.simplefilter("always")
            assert fs.is_supported("get-supported-components", str) == "unsupported"
        [warning] = [w for w in rec if "supported-components.property-exists" in str(w.message)]
        assert warning.filename == __file__

    @pytest.mark.parametrize("profile", ["robur", "purelymail"])
    def test_profiles_without_the_property(self, profile: str) -> None:
        features = FeatureSet(_resolve_features(profile))
        assert not features.is_supported("supported-components.property-exists")


class TestComponentSetFeatures:
    """Three questions about the component set, asked in three places.

    - ``supported-components.property-exists``: does a calendar report it?
    - ``supported-components.honoured``: does the server accept exactly what
      the property lists - every type when it is absent (RFC 4791 section 5.2.3)?
    - ``create-calendar.with-supported-component-types``: does a MKCALENDAR
      naming a set give a calendar with that set, and ``.multiple`` when the
      set names several types?
    """

    HONOURED = "supported-components.honoured"
    EXISTS = "supported-components.property-exists"
    CREATE = "create-calendar.with-supported-component-types"
    MULTIPLE = "create-calendar.with-supported-component-types.multiple"

    @pytest.mark.parametrize("feature", [HONOURED, EXISTS, CREATE, MULTIPLE])
    def test_defaults_to_full(self, feature: str) -> None:
        assert FeatureSet.FEATURES[feature]["default"] == {"support": "full"}
        assert FeatureSet().is_supported(feature, str) == "full"

    def test_an_absent_property_says_nothing_about_obedience(self) -> None:
        """The property is optional, so nothing below its absence is moot."""
        features = FeatureSet({self.EXISTS: {"support": "unsupported"}})
        assert features.is_supported(self.HONOURED, str) == "full"
        assert features.is_supported("supported-components", str) == "full"

    def test_disobedience_says_nothing_about_existence(self) -> None:
        features = FeatureSet({self.HONOURED: {"support": "broken"}})
        assert features.is_supported(self.EXISTS, str) == "full"
        assert features.is_supported("supported-components", str) == "full"

    def test_collapse_keeps_both_children(self) -> None:
        features = FeatureSet(
            {self.EXISTS: {"support": "unsupported"}, self.HONOURED: {"support": "unsupported"}}
        )
        listed = features.dotted_feature_set_list()
        assert self.EXISTS in listed
        assert self.HONOURED in listed
        assert "supported-components" not in listed

    def test_a_refused_multiple_leaves_creation_alone(self) -> None:
        """CCS: one type per calendar, but that one type is honoured."""
        features = FeatureSet({self.MULTIPLE: {"support": "unsupported"}})
        assert features.is_supported(self.CREATE, str) == "full"

    @pytest.mark.parametrize("ancestor", ["create-calendar", CREATE])
    def test_multiple_inherits_an_unprobeable_ancestor(self, ancestor: str) -> None:
        features = FeatureSet({ancestor: {"support": "unsupported"}})
        assert features.is_supported(self.MULTIPLE, str) == "unsupported"

    @pytest.mark.parametrize(
        ("profile", "expected"),
        [
            ## advertised, not obeyed: a VEVENT goes into a VTODO-only calendar
            ("bedework_3_10_3", {CREATE: "full", HONOURED: "broken"}),
            ("davical", {CREATE: "full", HONOURED: "broken"}),
            ("synology", {CREATE: "full", HONOURED: "broken"}),
            ("stalwart_0_16", {CREATE: "full", HONOURED: "broken"}),
            ## the calendar is VEVENT-only, whatever was asked for
            ("bedework_5_0_0", {CREATE: "unsupported", HONOURED: "full"}),
            ("stalwart_1_1", {CREATE: "full", HONOURED: "full"}),
            ("sogo", {CREATE: "unsupported", EXISTS: "full"}),
            ("gmx", {CREATE: "unsupported", MULTIPLE: "unknown"}),
            ("yahoo", {CREATE: "unknown"}),
            ("ccs", {CREATE: "full", MULTIPLE: "unsupported"}),
            ("robur", {EXISTS: "unsupported", HONOURED: "broken"}),
            ("purelymail", {EXISTS: "unsupported", HONOURED: "broken"}),
        ],
    )
    def test_profiles(self, profile: str, expected: dict[str, str]) -> None:
        features = FeatureSet(_resolve_features(profile))
        for feature, support in expected.items():
            assert features.is_supported(feature, str) == support, feature


class TestObservationBool:
    """A server-observation is not supported or unsupported - it is observed
    to be True or False, stored as ``{"value": <bool>}``.  A client-feature
    reads as its ``enable`` flag.  Neither is inverted."""

    HAS_CAL = "get-current-user-principal.has-calendar"

    def test_set_false_stores_value_false(self) -> None:
        features = FeatureSet()
        features.set_feature(self.HAS_CAL, False)
        assert features.is_supported(self.HAS_CAL, dict) == {"value": False}
        assert features.is_supported(self.HAS_CAL) is False

    def test_set_true_stores_value_true(self) -> None:
        features = FeatureSet()
        features.set_feature(self.HAS_CAL, True)
        assert features.is_supported(self.HAS_CAL, dict) == {"value": True}
        assert features.is_supported(self.HAS_CAL) is True

    def test_bool_in_config_dict(self) -> None:
        assert FeatureSet({self.HAS_CAL: False}).is_supported(self.HAS_CAL) is False
        assert FeatureSet({self.HAS_CAL: True}).is_supported(self.HAS_CAL) is True

    def test_default_is_true(self) -> None:
        assert FeatureSet().is_supported(self.HAS_CAL) is True

    @pytest.mark.parametrize(
        ("node", "expected"),
        [
            ({"observed": True}, True),
            ({"observed": False}, False),
            ({"support": "full"}, True),
            ({"support": "unsupported"}, False),
        ],
    )
    def test_legacy_nodes(self, node: dict, expected: bool) -> None:
        assert FeatureSet({self.HAS_CAL: node}).is_supported(self.HAS_CAL) is expected

    def test_profiles_use_value(self) -> None:
        """Server profiles should describe an observation with 'value' only."""
        from caldav import compatibility_hints

        for name, profile in vars(compatibility_hints).items():
            if not isinstance(profile, dict) or self.HAS_CAL not in profile:
                continue
            assert set(profile[self.HAS_CAL]) == {"value"}, name

    def test_rate_limit_bool_follows_enable(self) -> None:
        assert FeatureSet().is_supported("rate-limit") is False
        assert FeatureSet({"rate-limit": {"enable": False}}).is_supported("rate-limit") is False
        assert FeatureSet({"rate-limit": {"enable": True}}).is_supported("rate-limit") is True

    @pytest.mark.parametrize("value", [True, False])
    def test_client_feature_bool_stores_enable(self, value: bool) -> None:
        assert FeatureSet({"rate-limit": value}).is_supported("rate-limit", dict) == {
            "enable": value
        }
        features = FeatureSet()
        features.set_feature("rate-limit", value)
        assert features.is_supported("rate-limit", dict) == {"enable": value}
        assert features.is_supported("rate-limit") is value

    @pytest.mark.parametrize(("support", "expected"), [("full", True), ("unsupported", False)])
    def test_client_feature_legacy_support(self, support: str, expected: bool) -> None:
        features = FeatureSet({"rate-limit": {"support": support}})
        assert features.is_supported("rate-limit") is expected

    def test_str_is_the_bool_spelled_out(self) -> None:
        assert FeatureSet({self.HAS_CAL: False}).is_supported(self.HAS_CAL, str) == "False"
        assert FeatureSet().is_supported(self.HAS_CAL, str) == "True"
        assert (
            FeatureSet({"rate-limit": {"enable": True}}).is_supported("rate-limit", str) == "True"
        )
        assert FeatureSet().is_supported("rate-limit", str) == "False"

    @pytest.mark.parametrize("feature", ["search-cache", "test-calendar", "auto-connect.url"])
    def test_bool_raises_for_types_without_a_bool_meaning(self, feature: str) -> None:
        with pytest.raises(TypeError):
            FeatureSet().is_supported(feature)

    def test_value_wins_over_legacy_keys(self) -> None:
        features = FeatureSet({self.HAS_CAL: {"support": "unsupported"}})
        features.set_feature(self.HAS_CAL, True)
        assert features.is_supported(self.HAS_CAL) is True

    def test_compact_keeps_value_node(self) -> None:
        features = FeatureSet({self.HAS_CAL: False})
        assert features.dotted_feature_set_list(compact=True)[self.HAS_CAL] == {"value": False}

    @pytest.mark.parametrize("profile", ["radicale", "davical", "davis"])
    def test_fresh_account_has_no_calendar(self, profile: str) -> None:
        from caldav import compatibility_hints

        features = FeatureSet(getattr(compatibility_hints, profile))
        assert features.is_supported(self.HAS_CAL) is False


class TestTodoStatusHints:
    """RFC 5545's statuses and RFC 10051's are hinted apart, so a server keeping
    the first and not the second (Ox) is full on the parent."""

    STATUS = "save-load.todo.status"
    RFC10051 = "save-load.todo.status.rfc10051"

    def test_ox_keeps_the_rfc_5545_statuses_only(self) -> None:
        features = FeatureSet(ch.ox)
        assert features.is_supported(self.STATUS, str) == "full"
        assert features.is_supported(self.RFC10051, dict)["values"] == []

    def test_zimbra_refuses_cancelled_and_maps_the_rfc_10051_statuses(self) -> None:
        features = FeatureSet(ch.zimbra_8_8)
        assert features.is_supported(self.STATUS, dict)["refused"] == ["CANCELLED"]
        assert features.is_supported(self.RFC10051, dict)["map"] == {
            "PENDING": "NEEDS-ACTION",
            "FAILED": "NEEDS-ACTION",
        }

    @pytest.mark.parametrize("profile", ["ox", "zimbra_8_8"])
    def test_a_profile_stating_the_parent_states_the_child(self, profile: str) -> None:
        """The child would otherwise inherit the parent's node, values and all."""
        hints = getattr(ch, profile)
        assert self.STATUS not in hints or self.RFC10051 in hints

    def test_rfc_10051_statuses_unknown_unless_probed(self) -> None:
        """An optional extension: a server not probed is not known to keep them."""
        assert FeatureSet({}).is_supported(self.RFC10051, str) == "unknown"

    def test_task_modes_unknown_unless_probed(self) -> None:
        """RFC 10051: absent means unsupported, but an unprobed server is not known to lack it."""
        assert FeatureSet({}).is_supported("supported-task-modes", str) == "unknown"
        assert FeatureSet(ch.ox).is_supported("supported-task-modes", str) == "unsupported"


class TestCalendarCreationRateLimit:
    """Nextcloud limits how many calendars an account may make in an hour.

    A client making many, like a test suite, reuses them instead: the limit is
    an extra key on the rate-limit client-feature, not a probed server-feature.
    """

    KEY = "create_calendar_per_hour"

    def test_the_key_is_documented(self) -> None:
        assert self.KEY in FeatureSet.FEATURES["rate-limit"]["extra_keys"]

    def test_ecloud_declares_its_limit(self) -> None:
        assert FeatureSet(ch.ecloud).is_supported("rate-limit", dict)[self.KEY] == 10

    def test_absent_on_a_server_without_one(self) -> None:
        assert self.KEY not in FeatureSet(ch.baikal).is_supported("rate-limit", dict)


class TestDefaultOpaqueObservation:
    """create-calendar.default-opaque is an observation below the
    server-feature create-calendar: a profile that sets create-calendar
    would have its support level answer for the observation, so such a
    profile spells the observation out."""

    def test_every_profile_setting_create_calendar_spells_it_out(self) -> None:
        for name, profile in _profiles().items():
            if "create-calendar" in profile:
                assert "create-calendar.default-opaque" in profile, name

    @pytest.mark.parametrize("name", ["posteo", "gmx", "bedework_5_0_0", "baikal_old"])
    def test_the_observation_is_a_bool(self, name: str) -> None:
        assert FeatureSet(getattr(ch, name)).is_supported(
            "create-calendar.default-opaque", dict
        ) in (
            {"value": True},
            {"value": False},
        )
