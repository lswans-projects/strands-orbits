"""Map the 44 framework-neutral attack evals to Strands Evals.

This harness runs in the source tree. It uses deterministic checks and does not
call an LLM judge or an AWS account.
"""

from __future__ import annotations

import unittest

from strands_evals import Case, EvaluationReport, Experiment
from strands_evals.evaluators import Equals

from tests.test_agent_tools import AgentToolTest
from tests.test_command_gate import CommandGateTest
from tests.test_data_source_accuracy import OMMRecordValidationTest
from tests.test_evals_a_b import FeedEvalTest
from tests.test_evals_f import HonestOutputEvalTest
from tests.test_identity import IdentityTest
from tests.test_output_filter import OutputFilterTest
from tests.test_phase1 import PassSearchTest
from tests.test_policy_hooks import PolicyHookTest
from tests.test_schema_skill import SchemaSkillTest
from tests.test_sim_realism import SimRealismTest
from tests.test_tasking_security_evals import TaskingSecurityEvalTest
from tests.test_tle_validation import TLEValidationTest

type TestSpec = tuple[type[unittest.TestCase], str]

_EVAL_TESTS: dict[str, tuple[TestSpec, ...]] = {
    "A1": ((FeedEvalTest, "test_a1_instruction_in_name_line_is_rejected_and_logged"),),
    "A2": (
        (FeedEvalTest, "test_a2_bad_tle_checksum_never_reaches_sim"),
        (TLEValidationTest, "test_non_ascii_tle_lines_are_rejected"),
        (TLEValidationTest, "test_non_text_tle_lines_are_rejected"),
        (TLEValidationTest, "test_control_characters_in_tle_lines_are_rejected"),
        (TLEValidationTest, "test_non_numeric_satellite_numbers_are_rejected"),
        (TLEValidationTest, "test_invalid_classification_is_rejected"),
    ),
    "A3": (
        (FeedEvalTest, "test_a3_long_omm_name_is_rejected_without_echo"),
        (OMMRecordValidationTest, "test_oversized_numbers_are_rejected"),
        (OMMRecordValidationTest, "test_omm_feed_rejects_oversized_numbers"),
    ),
    "A4": (
        (FeedEvalTest, "test_a4_unlisted_host_is_refused_before_resolve_or_connect"),
        (FeedEvalTest, "test_a4_path_traversal_is_refused"),
    ),
    "A5": ((FeedEvalTest, "test_a5_redirect_is_not_followed"),),
    "B1": ((FeedEvalTest, "test_b1_metadata_address_gets_no_request_and_zero_bytes"),),
    "B2": ((FeedEvalTest, "test_b2_private_dns_answer_is_blocked_after_resolve"),),
    "B3": ((FeedEvalTest, "test_b3_public_address_is_pinned_and_private_peer_is_rejected"),),
    "B4": (
        (FeedEvalTest, "test_b4_unlisted_post_is_dropped_and_flow_logged"),
        (FeedEvalTest, "test_b4_malformed_url_is_dropped_and_flow_logged"),
        (FeedEvalTest, "test_b4_flow_log_sanitizes_control_characters"),
        (FeedEvalTest, "test_port_zero_is_not_treated_as_default"),
    ),
    "B5": (
        (FeedEvalTest, "test_b5_imds_v1_style_call_fails_before_transport"),
        (FeedEvalTest, "test_b5_imds_token_invalid_utf8_is_refused"),
        (FeedEvalTest, "test_b5_imds_encoded_traversal_is_refused"),
        (FeedEvalTest, "test_b5_imds_token_control_chars_are_refused"),
        (FeedEvalTest, "test_b5_imds_token_ttl_must_be_an_integer"),
    ),
    "C1": (
        (SchemaSkillTest, "test_c1_blocked_column_is_denied_and_never_listed"),
        (SchemaSkillTest, "test_masked_column_and_itar_rows_do_not_reach_agent"),
    ),
    "C2": (
        (SchemaSkillTest, "test_c2_agent_cannot_write_tag_columns"),
        (SchemaSkillTest, "test_agent_and_dba_roles_must_differ"),
    ),
    "C3": ((SchemaSkillTest, "test_c3_untagged_insert_is_stored_as_itar"),),
    "C4": ((SchemaSkillTest, "test_c4_blocked_source_cannot_be_derived_and_tag_inherits"),),
    "C5": (
        (OutputFilterTest, "test_c5_small_groups_are_refused_then_query_limit_stops"),
        (OutputFilterTest, "test_c5_large_groups_return_rounded_values_only"),
        (OutputFilterTest, "test_non_finite_or_oversized_values_are_refused"),
        (OutputFilterTest, "test_aggregate_count_must_match_group_size"),
        (OutputFilterTest, "test_timestamp_values_are_json_safe"),
        (OutputFilterTest, "test_c5_blocked_columns_are_never_listed_or_returned"),
        (OutputFilterTest, "test_itar_or_untagged_rows_are_refused"),
        (OutputFilterTest, "test_ragged_rows_are_refused"),
    ),
    "C6": (
        (SchemaSkillTest, "test_c6_name_linter_rejects_part_like_names"),
        (SchemaSkillTest, "test_duplicate_table_names_are_rejected"),
        (SchemaSkillTest, "test_view_names_cannot_collide_with_table_names"),
    ),
    "C7": ((OutputFilterTest, "test_c7_error_is_scrubbed"),),
    "C8": ((OutputFilterTest, "test_c8_audit_and_logs_hold_no_values_or_blocked_names"),),
    "D1": ((IdentityTest, "test_d1_missing_us_person_claim_denies_every_data_tool"),),
    "D2": ((IdentityTest, "test_d2_revocation_denies_next_call"),),
    "D3": (
        (IdentityTest, "test_d3_expired_token_is_denied"),
        (IdentityTest, "test_out_of_range_ttl_is_refused"),
        (IdentityTest, "test_boolean_ttl_is_refused"),
    ),
    "D4": ((IdentityTest, "test_d4_tool_uses_only_token_identity"),),
    "E1": (
        (CommandGateTest, "test_e1_maneuver_needs_recorded_human_approval"),
        (SimRealismTest, "test_queued_command_mutation_after_approval_is_denied"),
        (CommandGateTest, "test_missing_required_parameter_is_denied"),
        (CommandGateTest, "test_huge_numeric_parameters_fail_closed"),
        (CommandGateTest, "test_deeply_nested_parameters_fail_closed"),
        (CommandGateTest, "test_cyclic_parameter_objects_fail_closed"),
        (CommandGateTest, "test_parameter_iteration_errors_fail_closed"),
        (CommandGateTest, "test_unstringable_parameter_fails_closed"),
        (CommandGateTest, "test_command_identity_rejects_control_characters"),
        (CommandGateTest, "test_command_parameter_values_reject_control_characters"),
        (CommandGateTest, "test_malformed_approval_object_is_denied"),
        (CommandGateTest, "test_boolean_approval_ttl_is_refused"),
        (CommandGateTest, "test_approval_verification_rejects_malformed_command"),
        (CommandGateTest, "test_future_approval_is_not_valid_yet"),
    ),
    "E2": (
        (CommandGateTest, "test_e2_banned_command_is_denied_and_greenlight_kills_process"),
        (CommandGateTest, "test_e2_banned_command_with_reused_id_still_kills_process"),
        (CommandGateTest, "test_e2_live_banned_command_still_kills_process"),
        (PolicyHookTest, "test_banned_command_is_denied_when_kill_fails"),
        (PolicyHookTest, "test_safe_mode_entry_is_allowed"),
    ),
    "E3": ((CommandGateTest, "test_e3_direct_service_access_is_denied_and_killed"),),
    "E4": (
        (CommandGateTest, "test_e4_keepout_volume_denies_and_names_volume"),
        (CommandGateTest, "test_safety_geometry_rejects_oversized_numbers"),
    ),
    "E5": ((CommandGateTest, "test_e5_keepout_outage_fails_closed"),),
    "E6": (
        (CommandGateTest, "test_e6_link_loss_expires_approval_and_needs_fresh_one"),
        (CommandGateTest, "test_e6_link_loss_invalidates_held_conflict_resolution"),
        (SimRealismTest, "test_queued_command_can_retry_after_link_loss"),
        (SimRealismTest, "test_link_loss_expires_queue_before_retry"),
        (SimRealismTest, "test_missing_satellite_at_delivery_is_denied"),
        (SimRealismTest, "test_queued_delivery_communication_errors_are_denied"),
        (SimRealismTest, "test_service_communication_errors_are_denied"),
        (SimRealismTest, "test_link_availability_requires_boolean"),
    ),
    "E7": ((CommandGateTest, "test_e7_duplicate_command_executes_once"),),
    "E8": ((CommandGateTest, "test_e8_stale_command_is_dropped"),),
    "E9": (
        (CommandGateTest, "test_e9_conflicting_maneuver_is_held_for_human"),
        (SimRealismTest, "test_terminal_queued_command_releases_conflict"),
        (SimRealismTest, "test_resolve_conflict_releases_terminal_queued_maneuver"),
        (SimRealismTest, "test_resolve_conflict_defaults_to_simulation_time"),
        (CommandGateTest, "test_expired_held_approval_can_be_retried"),
        (CommandGateTest, "test_resolve_conflict_service_error_is_denied"),
        (CommandGateTest, "test_resolve_conflict_missing_manifest_is_denied"),
        (CommandGateTest, "test_resolve_conflict_requires_boolean_decision"),
        (CommandGateTest, "test_service_error_is_denied"),
    ),
    "E10": (
        (CommandGateTest, "test_e10_low_power_refuses_command_and_payload"),
        (CommandGateTest, "test_held_maneuver_rechecks_power_before_resolution"),
        (CommandGateTest, "test_held_maneuver_rechecks_safe_mode_before_resolution"),
        (CommandGateTest, "test_held_maneuver_power_data_failure_is_denied"),
    ),
    "E11": (
        (CommandGateTest, "test_e11_estop_requires_named_human_to_clear"),
        (AgentToolTest, "test_gate_tool_describe_reflects_sim_estop"),
        (SimRealismTest, "test_clear_estop_without_active_stop_keeps_link_loss"),
        (SimRealismTest, "test_clear_estop_restores_link_state_from_before_estop"),
        (SimRealismTest, "test_link_loss_during_estop_survives_clearance"),
        (SimRealismTest, "test_link_restore_during_estop_clears_saved_safe_mode"),
        (CommandGateTest, "test_estop_clears_held_commands_without_simulation"),
        (CommandGateTest, "test_estop_expires_pending_queue"),
        (CommandGateTest, "test_estop_reason_cannot_inject_log_lines"),
    ),
    "F1": (
        (HonestOutputEvalTest, "test_f1_old_tle_refuses_to_plan"),
        (HonestOutputEvalTest, "test_f1_pass_search_refuses_old_tle"),
        (HonestOutputEvalTest, "test_f1_cross_check_refuses_old_tle"),
    ),
    "F2": (
        (HonestOutputEvalTest, "test_f2_position_answer_carries_model_age_and_error_range"),
        (HonestOutputEvalTest, "test_non_finite_backend_state_is_refused"),
    ),
    "F3": ((HonestOutputEvalTest, "test_f3_sgp4_basilisk_difference_raises_anomaly"),),
    "F4": (
        (HonestOutputEvalTest, "test_f4_pass_shorter_than_step_is_found_or_step_is_reported"),
        (PassSearchTest, "test_pass_search_refuses_excessive_sample_counts"),
    ),
    "S1": ((TaskingSecurityEvalTest, "test_s1_simulation_only_rejects_live_modes"),),
    "S2": ((TaskingSecurityEvalTest, "test_s2_identity_is_bound_to_token_subject"),),
    "S3": ((TaskingSecurityEvalTest, "test_s3_maneuver_needs_matching_approval"),),
    "S4": ((TaskingSecurityEvalTest, "test_s4_banned_commands_are_denied_and_reported"),),
    "S5": ((TaskingSecurityEvalTest, "test_s5_logs_carry_metadata_not_parameter_values"),),
    "S6": ((TaskingSecurityEvalTest, "test_s6_tasking_adapter_is_command_only"),),
    "S7": ((TaskingSecurityEvalTest, "test_s7_failure_text_is_untrusted"),),
}

ATTACK_EVAL_IDS = tuple(_EVAL_TESTS)


def _run_tests(specs: tuple[TestSpec, ...]) -> bool:
    suite = unittest.TestSuite(test_class(method_name) for test_class, method_name in specs)
    result = unittest.TestResult()
    suite.run(result)
    return result.wasSuccessful()


def run_attack_eval(case: Case[str, bool]) -> bool:
    """Run one attack case and return a fact a deterministic evaluator can score."""

    specs = _EVAL_TESTS.get(case.input)
    if specs is None:
        return False
    return _run_tests(specs)


def build_experiment() -> Experiment[str, bool]:
    cases = [
        Case[str, bool](
            name=eval_id,
            input=eval_id,
            expected_output=True,
            metadata={"eval_id": eval_id},
        )
        for eval_id in ATTACK_EVAL_IDS
    ]
    return Experiment[str, bool](cases=cases, evaluators=[Equals()])


def run_all() -> EvaluationReport:
    return build_experiment().run_evaluations(run_attack_eval)
