# Gemini Live / ADK tool schemas (8 spec tools + 1 v3 extension)

Generated from `app/toolspec.py`. The same names and types are produced by ADK from the typed Python functions in `app/tools.py` (checked by `tests/test_toolspec.py`). `tool_context` is supplied by ADK and is not visible to the model; the caller's session is taken from the ADK session state, never from model arguments.

There is **no model-callable confirmation tool**. `prepare_*` only creates a server-side proposal (bound to session, request id and version, exact unit/donor ids, kind, scope, 90 s expiry, nonce). The user's separate push-to-talk audio goes to `POST /confirm/{aid}`, outside the agent. Only after that does `execute_confirmed_action` succeed.

| Tool | Kind | Parameters (all required) |
|---|---|---|
| `create_blood_request` | WRITE: draft | `age`: integer, `group`: string, `component`: string, `units`: integer, `hospital`: string, `reason`: string, `deadline`: string |
| `get_request_status` | READ | `rid`: string |
| `search_inventory` | READ | `rid`: string |
| `find_eligible_donors` | READ | `rid`: string, `radius`: integer |
| `prepare_reservation` | PROPOSE | `rid`: string, `ids`: array[string] |
| `prepare_donor_outreach` | PROPOSE | `rid`: string, `ids`: array[string] |
| `execute_confirmed_action` | EXECUTE | `aid`: string |
| `replan_procurement` | READ | `rid`: string |
| `set_contact_sharing` | WRITE: consent (v3) | `rid`: string, `consent`: boolean |

## Result shape

Every tool returns a JSON object with `status` = `ok`, `clarify` or `error`, plus ids and results. Errors carry `error_code`, `message` and a `next_step` the agent follows. Error codes: CLARIFY_ABO, CLARIFY_RH, CLARIFY_GROUP, CLARIFY_COMPONENT, CLARIFY_QUANTITY, CLARIFY_AGE, CLARIFY_DEADLINE, CLARIFY_HOSPITAL, UNKNOWN_HOSPITAL, CLARIFY_REASON, UNKNOWN_REQUEST, ACCESS_DENIED, NOT_VERIFIED, FULLY_COVERED, OVER_COVERAGE, NO_UNITS, UNIT_NOT_CONFIRMABLE, NO_DONORS, BATCH_TOO_LARGE, DONOR_NOT_ELIGIBLE, UNKNOWN_ACTION, NOT_CONFIRMED, CONFIRMATION_STALE, STALE_REQUEST, SCOPE_CHANGED.

## Full declarations (as sent to Gemini Live)

```json
[
  {
    "name": "create_blood_request",
    "description": "[WRITE: draft] Create a DRAFT blood request from what the user said. Nothing is reserved. Hospital staff must verify it before allocation. If the result has status 'clarify', ask the question and do not guess.",
    "parameters": {
      "type": "OBJECT",
      "properties": {
        "age": {
          "type": "INTEGER",
          "description": "Patient age in years.",
          "minimum": 0,
          "maximum": 120
        },
        "group": {
          "type": "STRING",
          "description": "Prescribed ABO and Rh group exactly as confirmed by the user, e.g. 'B-'. Never guess Rh.",
          "enum": [
            "O-",
            "O+",
            "A-",
            "A+",
            "B-",
            "B+",
            "AB-",
            "AB+"
          ]
        },
        "component": {
          "type": "STRING",
          "description": "Prescribed component. Ask if not stated; 'blood' or 'bottles' is not enough.",
          "enum": [
            "PRBC",
            "WHOLE_BLOOD",
            "PLATELETS",
            "FFP",
            "CRYO"
          ]
        },
        "units": {
          "type": "INTEGER",
          "description": "Prescribed number of units.",
          "minimum": 1,
          "maximum": 20
        },
        "hospital": {
          "type": "STRING",
          "description": "Receiving hospital and branch as said, or a hospital id like H-01."
        },
        "reason": {
          "type": "STRING",
          "description": "Clinical reason in a few words, e.g. 'planned surgery' or 'accident'."
        },
        "deadline": {
          "type": "STRING",
          "description": "Exact needed-by date and time in ISO 8601 with timezone, e.g. 2026-12-06T08:00+05:30. Convert 'tomorrow 8 AM' using the current local time and read it back."
        }
      },
      "required": [
        "age",
        "group",
        "component",
        "units",
        "hospital",
        "reason",
        "deadline"
      ]
    }
  },
  {
    "name": "get_request_status",
    "description": "[READ] Authorised read of a request: state, covered and outstanding units, actions, appointments and escalations.",
    "parameters": {
      "type": "OBJECT",
      "properties": {
        "rid": {
          "type": "STRING",
          "description": "Request id, e.g. R-1A2B3C."
        }
      },
      "required": [
        "rid"
      ]
    }
  },
  {
    "name": "search_inventory",
    "description": "[READ] Search approved (simulated) stock for the request. Confirmable units can be proposed; provisional units need live confirmation from the facility first.",
    "parameters": {
      "type": "OBJECT",
      "properties": {
        "rid": {
          "type": "STRING",
          "description": "Request id."
        }
      },
      "required": [
        "rid"
      ]
    }
  },
  {
    "name": "find_eligible_donors",
    "description": "[READ] List potential consenting donors within a radius band (5, 15, 30, 50 or 100 km). Preliminary only; donors are not units.",
    "parameters": {
      "type": "OBJECT",
      "properties": {
        "rid": {
          "type": "STRING",
          "description": "Request id."
        },
        "radius": {
          "type": "INTEGER",
          "description": "Radius in km: 5, 15, 30, 50 or 100.",
          "minimum": 1,
          "maximum": 100
        }
      },
      "required": [
        "rid",
        "radius"
      ]
    }
  },
  {
    "name": "prepare_reservation",
    "description": "[PROPOSE] PROPOSAL ONLY: prepares a reservation of specific unit ids and returns a read-back with a spoken challenge. Nothing is reserved.",
    "parameters": {
      "type": "OBJECT",
      "properties": {
        "rid": {
          "type": "STRING",
          "description": "Request id."
        },
        "ids": {
          "type": "ARRAY",
          "items": {
            "type": "STRING"
          },
          "description": "Unit ids from search_inventory 'confirmable', at most the outstanding count."
        }
      },
      "required": [
        "rid",
        "ids"
      ]
    }
  },
  {
    "name": "prepare_donor_outreach",
    "description": "[PROPOSE] PROPOSAL ONLY: prepares invitations to a bounded batch of donors and returns a read-back with a spoken challenge. No donor is contacted.",
    "parameters": {
      "type": "OBJECT",
      "properties": {
        "rid": {
          "type": "STRING",
          "description": "Request id."
        },
        "ids": {
          "type": "ARRAY",
          "items": {
            "type": "STRING"
          },
          "description": "Donor ids from find_eligible_donors, at most 5."
        }
      },
      "required": [
        "rid",
        "ids"
      ]
    }
  },
  {
    "name": "execute_confirmed_action",
    "description": "[EXECUTE] Execute an action ONLY after the system tells you the user confirmed it through the separate confirmation service. Fails safely if not confirmed, expired or out of date.",
    "parameters": {
      "type": "OBJECT",
      "properties": {
        "aid": {
          "type": "STRING",
          "description": "Action id from a prepare_* result."
        }
      },
      "required": [
        "aid"
      ]
    }
  },
  {
    "name": "replan_procurement",
    "description": "[READ] Read-only plan for the remaining gap: stock, donor bands, escalation.",
    "parameters": {
      "type": "OBJECT",
      "properties": {
        "rid": {
          "type": "STRING",
          "description": "Request id."
        }
      },
      "required": [
        "rid"
      ]
    }
  },
  {
    "name": "set_contact_sharing",
    "description": "[WRITE: consent] Record the user's explicit answer to: 'May we share your phone number with donors who agree to donate and also agree to share theirs?' Contacts are exchanged only when both agree. Call only after the user clearly answers.",
    "parameters": {
      "type": "OBJECT",
      "properties": {
        "rid": {
          "type": "STRING",
          "description": "Request id."
        },
        "consent": {
          "type": "BOOLEAN",
          "description": "True only if the user clearly said yes."
        }
      },
      "required": [
        "rid",
        "consent"
      ]
    }
  }
]
```

## Donor call agent tool

`record_donor_reply(will_donate: boolean, share_contact: boolean)`: the appointment comes from the call, never from the model.
