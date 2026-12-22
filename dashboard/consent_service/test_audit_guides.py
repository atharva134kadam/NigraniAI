"""Tests for audit_guides.py (database activity setup guides). Run from the dashboard folder:

    python consent_service/test_audit_guides.py

No database needed. Every guide's SQL was also run on a real database before it was merged: PostgreSQL 16
with pgAudit 16 (and the Supabase SQL on it with an authenticator login), MariaDB 11.4 and MySQL 8.4. See
docs/contracts/C9-database-activity.md, "Turning database activity on".
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_guides as g  # noqa: E402

TABLES = ["patients", "public.lab_results", "billing.invoices", "patients"]


def all_code(x):
    return "\n".join([s["code"] for s in x["steps"]] + [x["check"]["code"], x["undo"]["code"]])


class Guides(unittest.TestCase):
    def test_every_kind_has_steps_a_check_an_undo_and_a_way_in(self):
        for k in g.KINDS:
            x = g.guide(k, TABLES)
            self.assertEqual(x["kind"], k)
            self.assertTrue(x["steps"] and x["check"]["text"] and x["undo"]["code"], k)
            self.assertIn(x["sends"], ("/ingest?format=postgres_log", "/ingest?format=mysql_audit", "/ingest?format=mysql_log",
                                       "supabase_puller"), k)

    def test_postgres_audits_exactly_the_personal_tables(self):
        code = all_code(g.guide("postgres", TABLES))
        grants = re.findall(r"GRANT SELECT, INSERT, UPDATE, DELETE ON (\S+) TO \"nigrani_auditor\";", code)
        self.assertEqual(grants, ['"public"."patients"', '"public"."lab_results"', '"billing"."invoices"'], "each table once, schema kept")
        self.assertIn("ALTER SYSTEM SET pgaudit.role = 'nigrani_auditor';", code)
        self.assertIn("ALTER SYSTEM SET pgaudit.log_parameter = off;", code)
        self.assertIn("ALTER ROLE \"nigrani_reader\" SET pgaudit.role = '';", code, "NigraniAI's own reads are left out")
        self.assertIn("log_line_prefix = '%m [%p] %q%u@%d '", code, "the prefix contract C9 asks for")
        self.assertIn("fluent-bit/postgres.conf", code)
        self.assertIn('DROP ROLE "nigrani_auditor";', code)

    def test_supabase_is_set_per_role(self):
        x = g.guide("supabase", ["customers"])
        code = all_code(x)
        self.assertNotIn("ALTER SYSTEM", code, "Supabase doesn't allow it")
        for r in ("authenticator", "postgres"):
            self.assertIn(f"alter role \"{r}\" set pgaudit.role to 'nigrani_auditor';", code)
            self.assertIn(f"alter role \"{r}\" set pgaudit.role to '';", code)
        self.assertNotIn('"nigrani_reader" set', code)
        self.assertEqual(x["sends"], "supabase_puller")
        self.assertIn("Logs: read only", " ".join(s["text"] for s in x["steps"]))

    def test_mysql_family(self):
        m = all_code(g.guide("mariadb", TABLES))
        self.assertIn("SET GLOBAL server_audit_excl_users = 'nigrani_reader';", m)
        self.assertIn("server_audit = FORCE_PLUS_PERMANENT", m, "kept after a restart")
        self.assertIn("audit_log_exclude_accounts = 'nigrani_reader@%'", all_code(g.guide("percona", [])))
        self.assertIn("slow_query_log = 1", all_code(g.guide("mysql", [])))
        self.assertEqual(g.guide("mysql", [])["sends"], "/ingest?format=mysql_log")

    def test_choices_follow_the_database(self):
        self.assertEqual([c["kind"] for c in g.guides_for("mysql")], ["mariadb", "percona", "mysql"])
        self.assertEqual([c["kind"] for c in g.guides_for("supabase")], ["supabase"])

    def test_names_are_checked_and_quoted(self):
        for bad in ['x"; DROP TABLE y; --', "a`b", "x;y", "", "a..b", "1abc"]:
            with self.assertRaises(g.GuideError, msg=bad):
                g.guide("postgres", [bad])
        self.assertIn('"public"."Order Items"', all_code(g.guide("postgres", ["Order Items"])))
        with self.assertRaises(g.GuideError):
            g.guide("postgres", [])
        with self.assertRaises(g.GuideError):
            g.guide("oracle", TABLES)
        with self.assertRaises(g.GuideError):
            g.guide("postgres", TABLES, reader="x'; --")
        with self.assertRaises(g.GuideError):
            g.guide("postgres", [f"t{i}" for i in range(201)])


if __name__ == "__main__":
    unittest.main(verbosity=1)
