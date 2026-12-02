import copy

import pytest
from gladier.base import GladierBaseTool
from gladier.flow_builder.compute import ComputeFlowBuilderv2, ComputeFlowBuilderv3
from gladier.flow_builder.flow import FlowBuilder
from gladier.exc import FlowGenException, FlowModifierException


def mock_func():
    pass


def mock_func2():
    pass


class MyTool(GladierBaseTool):
    compute_functions = [mock_func, mock_func2]


def test_basic_modifiers():
    mods = {
        mock_func2: {
            "payload": mock_func,
        }
    }
    builder = ComputeFlowBuilderv2(MyTool())
    fd = builder.apply_modifiers(mods, builder.get_flow_definition())
    assert len(fd["States"]) == 2
    assert (
        fd["States"]["MockFunc2"]["Parameters"]["tasks"][0]["payload.$"]
        == "$.MockFunc.details.results"
    )


def test_invalid_modifiers():
    builder = ComputeFlowBuilderv2(MyTool())
    with pytest.raises(FlowGenException):
        builder.apply_modifiers([], builder.get_flow_definition())


def test_missing_modifiers():
    mods = {
        "mock_func3": {
            "payload": mock_func,
        }
    }
    builder = ComputeFlowBuilderv2(MyTool())
    with pytest.raises(FlowGenException):
        builder.apply_modifiers(mods, builder.get_flow_definition())


def test_unsupported_modifiers():
    mods = {
        "mock_func2": {
            "plumbus": mock_func,
        }
    }
    builder = ComputeFlowBuilderv2(MyTool())
    with pytest.raises(FlowGenException):
        builder.apply_modifiers(mods, builder.get_flow_definition())


def test_duplicated_tools():
    builder = ComputeFlowBuilderv2(MyTool())

    mods = {"mock_func2": {"payload": "mock_func"}}
    flow_definition = {
        "States": {
            "MockFunc": {"Parameters": {"tasks": [{"payload": "foo"}]}},
            "MockFunc2": {"Parameters": {"tasks": [{"payload": "bar"}]}},
        }
    }

    builder.apply_modifiers(mods, flow_definition)
    mock2_pl = flow_definition["States"]["MockFunc2"]["Parameters"]["tasks"][0][
        "payload.$"
    ]
    assert mock2_pl == "$.MockFunc.details.results"


def get_task(flow_definition, state="MockFunc2"):
    return flow_definition["States"][state]["Parameters"]["tasks"][0]


def apply(mods, builder=None):
    builder = builder or ComputeFlowBuilderv2(MyTool())
    return builder.apply_modifiers(mods, builder.get_flow_definition())


def test_expression_modifier():
    fd = apply({mock_func2: {"payload": "=1 + 2"}})
    task = get_task(fd)
    assert task["payload.="] == "1 + 2"
    assert "payload.$" not in task and "payload" not in task


def test_expression_modifier_compute_v3():
    fd = apply(
        {mock_func2: {"user_endpoint_config": "= {'a': 1}"}},
        ComputeFlowBuilderv3(MyTool()),
    )
    parameters = fd["States"]["MockFunc2"]["Parameters"]
    assert parameters["user_endpoint_config.="] == " {'a': 1}"
    assert "user_endpoint_config.$" not in parameters


@pytest.mark.parametrize(
    "first, second, expected",
    [
        ("=1 + 2", "mock_func", ("payload.$", "$.MockFunc.details.results")),
        ("mock_func", "=1 + 2", ("payload.=", "1 + 2")),
        ("=1 + 2", "=3 + 4", ("payload.=", "3 + 4")),
        ("$.input.a", "=3 + 4", ("payload.=", "3 + 4")),
    ],
)
def test_modifiers_replace_any_suffix(first, second, expected):
    builder = ComputeFlowBuilderv2(MyTool())
    fd = builder.get_flow_definition()
    builder.apply_modifiers({mock_func2: {"payload": first}}, fd)
    builder.apply_modifiers({mock_func2: {"payload": second}}, fd)
    task = get_task(fd)
    assert [k for k in task if k.startswith("payload")] == [expected[0]]
    assert task[expected[0]] == expected[1]


def test_top_level_modifiers_have_no_suffix():
    # Flows rejects suffixed top level fields with "extra fields not permitted"
    fd = apply({mock_func2: {"ResultPath": "$.Custom", "InputPath": "$.input.x"}})
    state = fd["States"]["MockFunc2"]
    assert state["ResultPath"] == "$.Custom"
    assert state["InputPath"] == "$.input.x"
    assert not any(k.endswith((".$", ".=")) for k in state)


def test_top_level_modifier_state_name_becomes_result_path():
    fd = apply({mock_func2: {"InputPath": "mock_func"}})
    assert fd["States"]["MockFunc2"]["InputPath"] == "$.MockFunc.details.results"


def test_top_level_modifier_rejects_expression():
    with pytest.raises(FlowModifierException):
        apply({mock_func2: {"WaitTime": "=300 + 1"}})


def test_parameters_modifier_dict_is_used_as_written():
    parameters = {
        "delete.=": "1 + 2",
        "whole_input.$": "$",
        "context.$": "$$.Context.run_id",
        "path.$": "$.input.path",
        "banner": "=== done ===",
        # Suffixes are never added for the caller
        "unsuffixed": "$.input.path",
        "nested": {"a.=": "3", "b.$": "$.input.b"},
        "plain": 5,
        "tasks": [{"function_id.$": "$.input.fid"}],
    }
    fd = apply({mock_func2: {"Parameters": parameters}})
    assert fd["States"]["MockFunc2"]["Parameters"] == parameters


class CustomFlowTool(GladierBaseTool):
    flow_definition = {
        "StartAt": "Evaluate",
        "States": {
            "Evaluate": {
                "Type": "ExpressionEval",
                "Parameters": {
                    "first.$": "$.input.first",
                    "second": "static",
                    "third.=": "1 + 1",
                    "DATA": [{"a": "b"}],
                },
                "ResultPath": "$.Evaluate",
                "Next": "Other",
            },
            "Other": {"Type": "Pass", "End": True},
        },
    }


def custom_flow_builder():
    builder = FlowBuilder(CustomFlowTool())
    # Like ToolChain, work on a copy of the tool's flow definition
    return builder, builder.get_flow_definition()


def test_custom_flow_builder_uses_tool_flow():
    builder, flow = custom_flow_builder()
    assert builder.get_flow_state_names() == ["Evaluate", "Other"]
    # Applying modifiers never changes the tool's own flow definition
    builder.apply_modifiers({"Evaluate": {"Parameters": {"first": "=2"}}}, flow)
    assert CustomFlowTool.flow_definition["States"]["Evaluate"]["Parameters"]["first.$"]


def test_custom_flow_parameters_are_merged():
    builder, flow = custom_flow_builder()
    mods = {
        "Evaluate": {
            "Parameters": {"first.=": "'x'", "second.=": "2 * 3", "new.$": "$.a"}
        }
    }
    builder.apply_modifiers(mods, flow)
    assert flow["States"]["Evaluate"]["Parameters"] == {
        # Same parameter with a different suffix is replaced, in the same position
        "first.=": "'x'",
        "second.=": "2 * 3",
        # Untouched parameters are unchanged
        "third.=": "1 + 1",
        "DATA": [{"a": "b"}],
        # New parameters are added
        "new.$": "$.a",
    }
    assert flow["States"]["Other"] == {"Type": "Pass", "End": True}


def test_custom_flow_other_state_fields_are_set():
    builder, flow = custom_flow_builder()
    builder.apply_modifiers({"Evaluate": {"ResultPath": "$.Custom"}}, flow)
    assert flow["States"]["Evaluate"]["ResultPath"] == "$.Custom"


def test_custom_flow_unknown_state_and_modifier():
    builder, flow = custom_flow_builder()
    with pytest.raises(FlowModifierException):
        builder.apply_modifiers({"Missing": {"Parameters": {"a": "b"}}}, flow)
    # Tools in a client only apply the modifiers matching their own states
    builder.apply_modifiers(
        {"Missing": {"Parameters": {"a": "b"}}}, flow, matching_only=True
    )
    with pytest.raises(FlowModifierException):
        builder.apply_modifiers({"Evaluate": {"first": "=2"}}, flow)


def compute_parameters(builder_cls, modifiers):
    builder = builder_cls(MyTool())
    fd = builder.apply_modifiers({mock_func2: modifiers}, builder.get_flow_definition())
    return fd["States"]["MockFunc2"]["Parameters"]


@pytest.mark.parametrize("parameters_first", [True, False])
def test_compute_modifiers_refine_parameters_in_any_order(parameters_first):
    # The Parameters dict replaces everything, but must not discard other modifiers
    items = [
        ("Parameters", {"endpoint_id.$": "$.input.from_parameters", "extra": "x"}),
        ("endpoint_id", "from_modifier"),
        ("task_group_id", "='group'"),
    ]
    modifiers = dict(items if parameters_first else reversed(items))
    assert compute_parameters(ComputeFlowBuilderv3, modifiers) == {
        "extra": "x",
        "endpoint_id.$": "$.input.from_modifier",
        "task_group_id.=": "'group'",
    }


@pytest.mark.parametrize("parameters_first", [True, False])
def test_compute_v2_task_modifiers_refine_parameters_in_any_order(parameters_first):
    items = [
        ("Parameters", {"tasks": [{"function.$": "$.input.f"}]}),
        ("endpoint", "my_endpoint"),
    ]
    modifiers = dict(items if parameters_first else reversed(items))
    assert compute_parameters(ComputeFlowBuilderv2, modifiers) == {
        "tasks": [{"function.$": "$.input.f", "endpoint.$": "$.input.my_endpoint"}]
    }


def test_modifiers_never_change_the_callers_values():
    parameters = {
        "endpoint_id.$": "$.input.a",
        "tasks": [{"function_id.$": "$.input.f"}],
    }
    modifiers = {"Parameters": parameters, "endpoint_id": "b", "tasks": [{"x": 1}]}
    expected = copy.deepcopy(modifiers)
    first = compute_parameters(ComputeFlowBuilderv3, modifiers)
    assert modifiers == expected
    # Reusing the same modifiers, as a class level definition is, gives the same flow
    assert compute_parameters(ComputeFlowBuilderv3, modifiers) == first


def test_custom_flow_modifiers_never_change_the_callers_values():
    builder, flow = custom_flow_builder()
    modifiers = {"Evaluate": {"Parameters": {"DATA": [{"a": "b"}]}}}
    expected = copy.deepcopy(modifiers)
    builder.apply_modifiers(modifiers, flow)
    flow["States"]["Evaluate"]["Parameters"]["DATA"][0]["a"] = "changed"
    assert modifiers == expected
