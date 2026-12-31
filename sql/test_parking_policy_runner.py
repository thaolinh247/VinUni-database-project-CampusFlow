"""Focused offline checks for Phase A classification and resume behavior."""
import unittest
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apply_parking_policy import alter_match, classify, enum_default_value, norm_table_clause
from parking_policy_manifest import OPERATIONS


class Cursor:
    def __init__(self, responses): self.responses = iter(responses)
    def execute(self, *_args): pass
    def fetchone(self): return next(self.responses)
    def fetchall(self): return next(self.responses)
    def close(self): pass


class Connection:
    def __init__(self, responses): self.responses = responses
    def cursor(self, **_kwargs): return Cursor(self.responses)


class RunnerChecks(unittest.TestCase):
    def test_manifest_is_phase_a_only_and_each_seed_is_individual(self):
        self.assertEqual(len(OPERATIONS), 11)
        self.assertEqual(sum(op.kind == "alter" for op in OPERATIONS), 2)
        self.assertEqual(sum(op.kind == "table" for op in OPERATIONS), 4)
        self.assertEqual(sum(op.kind == "seed" for op in OPERATIONS), 5)
        self.assertFalse(any(op.kind in {"procedure", "trigger", "view", "grant"} for op in OPERATIONS))

    def test_seed_absent_matching_and_conflict_states(self):
        seed = next(op for op in OPERATIONS if op.kind == "seed")
        self.assertEqual(classify(Connection([None]), seed)[0], "ABSENT")
        exact = {"area_code": seed.target, "area_name": "Designated car parking", "area_type": "CAR"}
        self.assertEqual(classify(Connection([{"1": 1}, exact]), seed)[0], "TARGET_MATCH")
        conflict = dict(exact, area_name="unexpected")
        self.assertEqual(classify(Connection([{"1": 1}, conflict]), seed)[0], "UNKNOWN_MISMATCH")

    def test_table_match_never_uses_existence_only(self):
        table = next(op for op in OPERATIONS if op.kind == "table")
        self.assertEqual(classify(Connection([{"1": 1}, {"Create Table": "CREATE TABLE parking_areas (area_id int) ENGINE=InnoDB"}]), table)[0], "UNKNOWN_MISMATCH")

    def test_mysql_enum_default_quotes_are_normalized_without_ignoring_attributes(self):
        vehicle_op = next(op for op in OPERATIONS if op.key == "vehicles_columns")
        def col(name, typ, nullable, default):
            return {"COLUMN_NAME": name, "COLUMN_TYPE": typ, "IS_NULLABLE": nullable,
                    "COLUMN_DEFAULT": default, "EXTRA": "", "GENERATION_EXPRESSION": "", "COLUMN_COMMENT": ""}
        metadata = [
            col("is_electric", "tinyint(1)", "NO", "0"),
            col("campus_service", "enum('NONE','TAXI','MOTORBIKE_TAXI','RIDE_HAILING')", "NO", "'NONE'"),
            col("battery_type", "varchar(80)", "YES", None),
            col("required_charger_type", "varchar(80)", "YES", None),
        ]
        checks = [
            {"CONSTRAINT_NAME": "ck_vehicle_battery_type", "CHECK_CLAUSE": "((`battery_type` is null) or (`is_electric` = true))"},
            {"CONSTRAINT_NAME": "ck_vehicle_charger_type", "CHECK_CLAUSE": "((`required_charger_type` is null) or (`is_electric` = true))"},
        ]
        self.assertEqual(enum_default_value("'NONE'"), "NONE")
        self.assertEqual(alter_match(Cursor([metadata, checks]), vehicle_op)[0], "TARGET_MATCH")
        metadata[1]["IS_NULLABLE"] = "YES"
        self.assertEqual(alter_match(Cursor([metadata, checks]), vehicle_op)[0], "UNKNOWN_MISMATCH")

    def test_mysql_8046_parking_registrations_show_create_normalization(self):
        op = next(op for op in OPERATIONS if op.key == "parking_registrations")
        actual = """CREATE TABLE `parking_registrations` (
  `registration_id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `vehicle_id` int unsigned NOT NULL,
  `session_id` bigint unsigned DEFAULT NULL,
  `expected_entry_at` datetime(3) NOT NULL,
  `expected_exit_at` datetime(3) NOT NULL,
  `notice_deadline_at` datetime(3) NOT NULL,
  `registered_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `registered_by` int unsigned NOT NULL,
  `pending_vehicle_id` int unsigned GENERATED ALWAYS AS (if((`session_id` is null),`vehicle_id`,NULL)) STORED,
  PRIMARY KEY (`registration_id`),
  UNIQUE KEY `uq_parking_registrations_pending_vehicle` (`pending_vehicle_id`),
  UNIQUE KEY `uq_parking_registrations_session` (`session_id`),
  KEY `ix_parking_registrations_vehicle_time` (`vehicle_id`,`expected_entry_at`),
  KEY `fk_parking_registrations_session_vehicle` (`session_id`,`vehicle_id`),
  KEY `fk_parking_registrations_guard` (`registered_by`),
  CONSTRAINT `fk_parking_registrations_guard` FOREIGN KEY (`registered_by`) REFERENCES `app_users` (`user_id`),
  CONSTRAINT `fk_parking_registrations_session_vehicle` FOREIGN KEY (`session_id`, `vehicle_id`) REFERENCES `parking_sessions` (`session_id`, `vehicle_id`),
  CONSTRAINT `fk_parking_registrations_vehicle` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicles` (`vehicle_id`),
  CONSTRAINT `ck_parking_registration_deadline` CHECK ((`notice_deadline_at` < (`expected_entry_at` + interval 1 day))),
  CONSTRAINT `ck_parking_registration_window` CHECK ((`expected_exit_at` > (`expected_entry_at` + interval 1 day)))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci"""
        result = classify(Connection([{"1": 1}, {"Create Table": actual}]), op)
        self.assertEqual(result[0], "TARGET_MATCH", result[1])

    def test_unrelated_extra_index_is_not_accepted_as_fk_support(self):
        op = next(op for op in OPERATIONS if op.key == "parking_registrations")
        parts = __import__("apply_parking_policy").clauses(op.sql)
        self.assertEqual(__import__("apply_parking_policy").implicit_fk_indexes(parts, parts), set())

    def test_parking_violations_mysql_defaults_charset_and_check_normalization(self):
        pairs = [
            ("period_no INT UNSIGNED NOT NULL DEFAULT 1", "period_no int unsigned not null default '1'"),
            ("details VARCHAR(255) NULL", "details varchar(255) DEFAULT NULL"),
            ("notified_at DATETIME(3) NULL", "notified_at datetime(3) default null"),
            ("relocated_at DATETIME(3) NULL", "relocated_at datetime(3) default null"),
            ("CONSTRAINT ck_parking_violation_fund CHECK (fee_fund = 'Student Support Fund')",
             "CONSTRAINT ck_parking_violation_fund CHECK (fee_fund = _utf8mb4'student support fund')"),
            ("CONSTRAINT ck_parking_violation_relocation CHECK ((relocated_at IS NULL AND relocation_cost_vnd IS NULL) OR (relocated_at IS NOT NULL AND relocation_cost_vnd IS NOT NULL))",
             "CONSTRAINT ck_parking_violation_relocation CHECK (((relocated_at IS NULL) AND (relocation_cost_vnd IS NULL)) OR ((relocated_at IS NOT NULL) AND (relocation_cost_vnd IS NOT NULL)))"),
            ("CONSTRAINT ck_parking_violation_notice CHECK (relocated_at IS NULL OR notified_at IS NOT NULL)",
             "CONSTRAINT ck_parking_violation_notice CHECK ((relocated_at IS NULL) OR (notified_at IS NOT NULL))"),
        ]
        for expected, actual in pairs:
            with self.subTest(expected=expected):
                self.assertEqual(norm_table_clause(expected), norm_table_clause(actual))
        self.assertNotEqual(
            norm_table_clause("CHECK (a AND (b OR c))"),
            norm_table_clause("CHECK ((a AND b) OR c)"),
        )
        self.assertNotEqual(
            norm_table_clause("CHECK (fee_fund = _latin1'student support fund')", "utf8mb4", "utf8mb4_0900_ai_ci"),
            norm_table_clause("CHECK (fee_fund = 'student support fund')", "utf8mb4", "utf8mb4_0900_ai_ci"),
        )


if __name__ == "__main__": unittest.main()
