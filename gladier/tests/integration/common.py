"""Shared by the integration tests"""

import time

# GCS mapped collections for Globus Tutorial Endpoint 1 and 2. The legacy tutorial endpoints have
# no data_access scope, so these are the "Globus Tutorial Collection 1" and "... 2" collections.
TUTORIAL_1 = "6c54cade-bde5-45c1-bdea-f4bd71dba2cc"
TUTORIAL_2 = "31ce9ba0-176d-45a5-add3-f37d233ba47d"

# Uses the current Transfer action provider, the legacy one is rejected by Flows
FLOW_DEFINITION = {
    "StartAt": "Transfer",
    "States": {
        "Transfer": {
            "Type": "Action",
            "ActionUrl": "https://transfer.actions.globus.org/transfer",
            "Parameters": {
                "source_endpoint.$": "$.input.transfer_source_endpoint_id",
                "destination_endpoint.$": "$.input.transfer_destination_endpoint_id",
                "DATA": [
                    {
                        "source_path.$": "$.input.source_transfer_path",
                        "destination_path.$": "$.input.destination_transfer_path",
                    }
                ],
            },
            "ResultPath": "$.TransferResult",
            "End": True,
        }
    },
}


def wait_for_run(client, run):
    """Wait for a flow run to finish, cancelling it if it stalls. Returns the final status"""
    status = run["status"]
    for _ in range(60):
        if status != "ACTIVE":
            break
        time.sleep(5)
        status = client.get_status(run["run_id"])["status"]
    if status in ("ACTIVE", "INACTIVE"):
        client.flows_manager.flows_client.cancel_run(run["run_id"])
    return status


def run_transfer(client, label):
    """Run a transfer between the tutorial endpoints, returns the final run status"""
    run = client.run_flow(
        {
            "input": {
                "transfer_source_endpoint_id": TUTORIAL_1,
                "transfer_destination_endpoint_id": TUTORIAL_2,
                "source_transfer_path": "/home/share/godata/file3.txt",
                "destination_transfer_path": f"/~/gladier-integration-{label}.txt",
            }
        },
        label=f"Gladier integration {label}",
    )
    return wait_for_run(client, run)
