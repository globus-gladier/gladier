# Integration tests

These tests run against the live Globus services (Auth, Flows, Transfer) using the Globus Tutorial
Collections 1 and 2. They deploy and run real flows, and take a couple of minutes. They are marked
`integration`, and skip themselves when their credentials aren't set, so a plain `pytest` run
does not exercise them.

The parent `conftest.py` mocks the Globus services for unit tests. `conftest.py` in this directory
turns those mocks off.

## Confidential client tests

Need a confidential client which can use the tutorial collections. Set its credentials, which also
makes Gladier use the `ConfidentialClientLoginManager`:

```bash
export GLADIER_CLIENT_ID=<client id>
export GLADIER_CLIENT_SECRET=<client secret>

pytest -m integration gladier/tests/integration
```

## UserApp test

Interactive. It logs in as you using Gladier's built-in native client id, so it needs `-s` so the
login prompt can read from the terminal. Without it the test is skipped.

```bash
pytest -m integration -s gladier/tests/integration/test_mapped_collections_user_app.py
```

Follow the printed URL, log in, and paste the code back into the terminal. The test ignores any
`GLADIER_CLIENT_ID` and `GLADIER_CLIENT_SECRET` set in your environment.

## Running everything

```bash
pytest -m integration -s gladier/tests/integration
```

## Notes

- Tokens and the flow ID are saved in a temporary directory for each test, and the flow is deleted
  afterwards.
- A new flow takes two client credentials grants on its first run. One deploys the flow, and one
  covers the flow's own scope, which can't be requested before the flow exists.
