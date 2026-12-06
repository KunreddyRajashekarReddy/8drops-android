"""The declarations given to Gemini Live must match the spec and the ADK functions."""

import inspect
import unittest

from app.tools import TOOL_FUNCS
from app.toolspec import TOOLS

SPEC = {  # spec section 10: S=string, I=integer, A=array of strings
    "create_blood_request": {"age": "I", "group": "S", "component": "S", "units": "I", "hospital": "S",
                             "reason": "S", "deadline": "S"},
    "get_request_status": {"rid": "S"},
    "search_inventory": {"rid": "S"},
    "find_eligible_donors": {"rid": "S", "radius": "I"},
    "prepare_reservation": {"rid": "S", "ids": "A"},
    "prepare_donor_outreach": {"rid": "S", "ids": "A"},
    "execute_confirmed_action": {"aid": "S"},
    "replan_procurement": {"rid": "S"},
    "set_contact_sharing": {"rid": "S", "consent": "B"},   # v3 extension for direct donor connection
    "save_language": {"language": "S"},                      # v4 extension: language preference
}
CODE = {"STRING": "S", "INTEGER": "I", "ARRAY": "A", "BOOLEAN": "B"}
PY = {str: "S", int: "I", list[str]: "A", bool: "B"}


class TestToolSpec(unittest.TestCase):
    def test_declarations_match_spec(self):
        self.assertEqual([t["name"] for t in TOOLS], list(SPEC))
        for t in TOOLS:
            props = t["parameters"]["properties"]
            self.assertEqual({k: CODE[v["type"]] for k, v in props.items()}, SPEC[t["name"]], t["name"])
            self.assertEqual(sorted(t["parameters"]["required"]), sorted(SPEC[t["name"]]))
            for v in props.values():
                if v["type"] == "ARRAY":
                    self.assertEqual(v["items"]["type"], "STRING")

    def test_python_functions_match_spec(self):
        self.assertEqual([f.__name__ for f in TOOL_FUNCS], list(SPEC))
        for f in TOOL_FUNCS:
            params = {n: p.annotation for n, p in inspect.signature(f).parameters.items() if n != "tool_context"}
            self.assertEqual({n: PY[a] for n, a in params.items()}, SPEC[f.__name__], f.__name__)

    def test_no_model_callable_confirmation_tool(self):
        names = {t["name"] for t in TOOLS}
        self.assertFalse({n for n in names if "confirm" in n and n != "execute_confirmed_action"})

    def test_adk_generated_schema_matches(self):
        try:
            from google.adk.tools import FunctionTool
        except Exception:
            self.skipTest("google-adk not installed")
        for f in TOOL_FUNCS:
            decl = FunctionTool(f)._get_declaration()
            js = decl.parameters_json_schema
            if js is None:  # older ADK versions fill .parameters instead
                js = decl.parameters.model_dump(exclude_none=True)
            got = {k: CODE[str(v["type"]).upper().split(".")[-1]] for k, v in js["properties"].items()}
            self.assertEqual(got, SPEC[f.__name__], f.__name__)
            self.assertNotIn("tool_context", js["properties"])


if __name__ == "__main__":
    unittest.main()
