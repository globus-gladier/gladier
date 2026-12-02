"""
Integration tests composing a flow from two Gladier Tools, each with its own flow definition:
one transfers a file, the other deletes it if an expression is true. The delete tool never
deletes anything by default, since it can't know what is safe to delete. A client sets the
condition with a flow modifier, without redefining the flow.

Skipped unless GLADIER_CLIENT_ID and GLADIER_CLIENT_SECRET are set. See README.md.
"""

import os

import pytest

from gladier import GladierBaseClient, GladierBaseTool, generate_flow_definition
from gladier.tests.integration.common import TUTORIAL_1, TUTORIAL_2, wait_for_run

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.getenv("GLADIER_CLIENT_ID") and os.getenv("GLADIER_CLIENT_SECRET")),
        reason="GLADIER_CLIENT_ID and GLADIER_CLIENT_SECRET are required",
    ),
]

DESTINATION_PATH = "/~/gladier-integration-delete-if.txt"


class TransferFile(GladierBaseTool):
    """Copy a file between collections"""

    flow_definition = {
        "StartAt": "InputTransfer",
        "States": {
            "InputTransfer": {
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
                "ResultPath": "$.InputTransfer",
                "WaitTime": 300,
                "End": True,
            },
        },
    }


class DeleteIf(GladierBaseTool):
    """
    Delete a file if an expression is true. This tool can't know what is safe to delete, so by
    default it never deletes anything.

    Clients decide when to delete by setting the ``delete`` expression on the
    ``DeleteIfEvaluate`` state with a flow modifier. The expression can use flow input and the
    results of earlier states, such as ``InputTransfer.status == 'SUCCEEDED'``::

        {"DeleteIfEvaluate": {"Parameters": {"delete.=": "<expression>"}}}

    The file is deleted from the collection in the ``delete_if_endpoint_id`` input, at the
    ``delete_if_path`` input.
    """

    flow_definition = {
        "StartAt": "DeleteIfEvaluate",
        "States": {
            "DeleteIfEvaluate": {
                "Type": "ExpressionEval",
                "Parameters": {"delete.=": "False"},
                "ResultPath": "$.DeleteIfEvaluate",
                "Next": "DeleteIfChoice",
            },
            "DeleteIfChoice": {
                "Type": "Choice",
                "Choices": [
                    {
                        "Variable": "$.DeleteIfEvaluate.delete",
                        "BooleanEquals": True,
                        "Next": "DeleteIfDelete",
                    },
                ],
                "Default": "DeleteIfSkip",
            },
            "DeleteIfDelete": {
                "Type": "Action",
                "ActionUrl": "https://transfer.actions.globus.org/delete",
                "Parameters": {
                    "endpoint.$": "$.input.delete_if_endpoint_id",
                    "recursive": True,
                    "DATA": [
                        {"DATA_TYPE": "delete_item", "path.$": "$.input.delete_if_path"}
                    ],
                },
                "ResultPath": "$.DeleteIfDelete",
                "WaitTime": 360,
                "End": True,
            },
            "DeleteIfSkip": {"Type": "Pass", "End": True},
        },
    }
    flow_transition_states = ["DeleteIfDelete", "DeleteIfSkip"]


@generate_flow_definition
class TransferAndDelete(GladierBaseClient):
    """Chains the flows of both tools and uses them as-is, so nothing is ever deleted"""

    mapped_collections = [TUTORIAL_1, TUTORIAL_2]
    gladier_tools = [TransferFile, DeleteIf]


@generate_flow_definition(
    modifiers={
        # Only the parameters being changed are given, the transfer keeps all of its others
        "InputTransfer": {"Parameters": {"label.=": "'gladier-delete-if'"}},
        "DeleteIfEvaluate": {
            "Parameters": {
                "delete.=": "InputTransfer.status == 'SUCCEEDED' and input.cleanup"
            }
        },
    }
)
class TransferAndDeleteIfRequested(GladierBaseClient):
    """Deletes the file if the transfer succeeded and the ``cleanup`` input is true"""

    mapped_collections = [TUTORIAL_1, TUTORIAL_2]
    gladier_tools = [TransferFile, DeleteIf]


def run_flow(client, **extra_input):
    """Transfer a file, then maybe delete it. Returns the run status and the flow output"""
    run = client.run_flow(
        {
            "input": {
                "transfer_source_endpoint_id": TUTORIAL_1,
                "transfer_destination_endpoint_id": TUTORIAL_2,
                "source_transfer_path": "/home/share/godata/file3.txt",
                "destination_transfer_path": DESTINATION_PATH,
                "delete_if_endpoint_id": TUTORIAL_2,
                "delete_if_path": DESTINATION_PATH,
                **extra_input,
            }
        },
        label="Gladier integration delete-if",
    )
    status = wait_for_run(client, run)
    return status, client.get_status(run["run_id"])["details"]["output"]


def test_modifiers_only_change_what_they_set(make_client):
    default = make_client(client_cls=TransferAndDelete).flow_definition["States"]
    modified = make_client(client_cls=TransferAndDeleteIfRequested).flow_definition[
        "States"
    ]

    assert default["DeleteIfEvaluate"]["Parameters"] == {"delete.=": "False"}
    assert modified["DeleteIfEvaluate"]["Parameters"] == {
        "delete.=": "InputTransfer.status == 'SUCCEEDED' and input.cleanup"
    }
    # Merged: the label is added and the other transfer parameters are untouched
    assert modified["InputTransfer"]["Parameters"] == {
        **default["InputTransfer"]["Parameters"],
        "label.=": "'gladier-delete-if'",
    }
    # The tools themselves are never modified
    assert DeleteIf.flow_definition["States"]["DeleteIfEvaluate"]["Parameters"] == {
        "delete.=": "False"
    }


def test_tools_never_delete_without_modifiers(make_client):
    """Without a condition from the client, the transferred file is left alone"""
    status, output = run_flow(make_client(client_cls=TransferAndDelete))
    assert status == "SUCCEEDED"
    assert output["DeleteIfEvaluate"] == {"delete": False}
    assert "DeleteIfDelete" not in output


@pytest.mark.parametrize("cleanup", [True, False])
def test_modified_expression_uses_flow_input(make_client, cleanup):
    """The modified expression also needs the ``cleanup`` input, given for each run"""
    client = make_client(client_cls=TransferAndDeleteIfRequested)
    status, output = run_flow(client, cleanup=cleanup)
    assert status == "SUCCEEDED"
    assert output["DeleteIfEvaluate"] == {"delete": cleanup}
    assert ("DeleteIfDelete" in output) is cleanup
