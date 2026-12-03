import copy
import logging
import typing as t
from gladier.exc import FlowModifierException, FlowGenException

log = logging.getLogger(__name__)


class FlowBuilder:
    """
    TODO: Apply modifiers to a specific tool

    But also, allow applying modifiers given a list of tools.
    """

    type = "Action"
    comment = ""
    action_url = ""
    wait_time = 300
    parameters = "$.input."
    exception_on_action_failure = True
    end = True

    VALID_STATE_MODIFIERS = {
        "Type",
        "ActionUrl",
        "WaitTime",
        "ExceptionOnActionFailure",
        "RunAs",
        "InputPath",
        "Parameters",
        "ResultPath",
        "Catch",
        "ActionScope",
        "Next",
        "End",
    }

    def __init__(self, tool):
        self.tool = tool

    def get_state_definition(self) -> dict:
        return {
            "Comment": self.comment,
            "Type": self.type,
            "ActionUrl": self.action_url,
            "ExceptionOnActionFailure": self.exception_on_action_failure,
            "Parameters": self.parameters,
            "ResultPath": f"$.{self.get_default_flow_state_name()}",
            "WaitTime": self.wait_time,
        }

    def get_flow_definition(self) -> dict:
        # Tools with their own flow definition are modified in place, otherwise a default
        # single state flow is built for the tool.
        if getattr(self.tool, "flow_definition", None):
            return copy.deepcopy(self.tool.get_flow_definition())
        return {
            "StartAt": self.get_default_flow_state_name(),
            "States": {self.get_default_flow_state_name(): self.get_state_definition()},
        }

    def get_applicable_modifiers(self, modifiers, matching_only=False):
        """
        Get modifiers that apply to this tool. Raise an exception if matching_only is true and modifiers do not
        apply to this tool.
        """
        applicable_modifiers = {}
        state_names = self.get_flow_state_names()
        for modifier_name, modifier_data in modifiers.items():
            modifier_state_name = self.get_state_name_from_modifier_name(modifier_name)
            if modifier_state_name in state_names:
                self.check_modifier(modifier_name, modifier_data)
                applicable_modifiers[modifier_state_name] = modifier_data

            else:
                log.debug(
                    f"Rejected {modifier_state_name} ({modifier_name}) from Tool {self}"
                )
                if matching_only is False:
                    raise FlowModifierException(f"Invalid Modifier {modifier_name}")
        return applicable_modifiers

        modifier_names = [
            self.get_state_name_from_modifier_name(m) for m in modifiers.keys()
        ]
        applicable_modifier_names = set(modifier_names).intersection(
            set(self.get_flow_state_names())
        )
        log.debug(
            f"Applicable Modifier Names for {self} with states ({self.get_flow_state_names()}): {applicable_modifier_names}"
        )
        return {
            name: mdata
            for name, mdata in modifiers.items()
            if name in applicable_modifier_names
        }

    def apply_modifiers(self, modifiers: dict, flow: dict, matching_only: bool = False):
        """
        Apply modifiers to the given flow. The flow is passed in externally, presumably by a separate entity building the
        code. ``matching_only`` will determine whether an exception is raised if modifiers passed in don't match the flow
        states on the flow, which can happen usually if flow evaluation is happening for all the states, where each tool is
        evaluated individually and modifiers that don't apply to a particular tool are skipped.

        :param modifiers: A dict of modifiers. {func/state: {flow_key_val.$: $.flow_value}}
        :param matching_only: if True, raise an exception if modifiers don't match up.

        """
        if not isinstance(modifiers, dict):
            raise FlowGenException("Modifiers must be a dict keyed by flow step name")

        # Hmm, only want to check this against the current list of possible modifiers in the flow managed by this flow builder.
        applicable_modifiers = self.get_applicable_modifiers(
            modifiers, matching_only=matching_only
        )
        log.debug(
            f"Applying Modifiers {modifiers.keys()} for tool {self}, matching_only={matching_only}, applied={applicable_modifiers.keys()}"
        )

        for name, mods in applicable_modifiers.items():
            state_name = self.get_state_name_from_modifier_name(name)
            flow["States"][state_name] = self.apply_modifier(
                flow["States"][state_name], mods, flow
            )
        return flow

    @staticmethod
    def parameters_first(state_modifiers: dict) -> t.List[t.Tuple[str, t.Any]]:
        """
        The modifiers for a state as (name, value) pairs, with ``Parameters`` first. Setting
        ``Parameters`` can replace parameters that other modifiers have already set, so it is
        always applied before them, and they refine it whatever order they were given in.
        """
        return sorted(state_modifiers.items(), key=lambda item: item[0] != "Parameters")

    def apply_modifier(
        self, flow_state: dict, state_modifiers: dict, flow_definition_reference: dict
    ):
        """
        Apply modifiers to a state defined by a tool's own flow definition. A ``Parameters``
        dict is merged into the state's existing Parameters, so only the parameters being
        changed need to be given. Everything else is set on the state as-is.
        """
        for modifier_name, value in self.parameters_first(state_modifiers):
            if modifier_name == "Parameters" and isinstance(value, dict):
                flow_state["Parameters"] = self.merge_parameters(
                    flow_state.get("Parameters") or {}, value
                )
            else:
                self.generic_set_modifier(
                    flow_state, modifier_name, value, flow_definition_reference
                )
        return flow_state

    @staticmethod
    def parameter_name(key: str) -> str:
        """The name of a parameter key without its ``.$`` or ``.=`` suffix"""
        return key[:-2] if key.endswith((".$", ".=")) else key

    def merge_parameters(self, existing: dict, new: dict) -> dict:
        """
        Merge ``new`` parameters into ``existing``. A new parameter replaces an existing one of
        the same name whatever suffix either has, so ``x.=`` replaces ``x.$``, and keeps its
        position. Parameters not in ``new`` are unchanged. Values are replaced as a whole,
        nested dicts and lists are not merged.
        """
        new_by_name = {
            self.parameter_name(k): (k, copy.deepcopy(v)) for k, v in new.items()
        }
        merged, replaced = {}, set()
        for key, value in existing.items():
            name = self.parameter_name(key)
            if name not in new_by_name:
                merged[key] = value
            elif name not in replaced:
                new_key, new_value = new_by_name[name]
                merged[new_key] = new_value
                replaced.add(name)
        for name, (new_key, new_value) in new_by_name.items():
            if name not in replaced:
                merged[new_key] = new_value
        return merged

    def get_state_name_from_modifier_name(self, modifier_name) -> str:
        """This should probably change in the future. Gladier allows you to pass in a few different types of names as modifiers
        for a given state. The modifier_name *may* be a string, but it could also be a function. This should be overridden
        to account for any allowed custom names."""
        return modifier_name

    def get_flow_state_names(self) -> t.List[str]:
        return list(self.get_flow_definition()["States"].keys())

    def get_default_flow_state_name(self) -> str:
        """
        Get the typical flow state name that should be expected by this tool.
        """
        return self.tool.__class__.__name__

    def get_state_result_path(self, state=None):
        state = state or self.get_flow_state_name()
        return f"$.{state}.details.results"

    def get_valid_modifier_names(self):
        return self.VALID_STATE_MODIFIERS

    def check_modifier(self, modifer_name: str, modifier_data: dict):
        for mod_name in modifier_data.keys():
            if mod_name not in self.get_valid_modifier_names():
                raise FlowModifierException(
                    f"Class {self.tool}: Unsupported modifier "
                    f'"{modifer_name}". The only supported modifiers are: '
                    f"{self.get_valid_modifier_names()}"
                )

    def generic_set_modifier(
        self, item, mod_name, mod_value, flow_definition_reference: dict
    ):
        """
        Set a single modifier on ``item``, which is either a flow state (for fields in
        ``VALID_STATE_MODIFIERS`` such as ``ResultPath``) or a dict within the state's Parameters
        (such as a compute task). The modifier value is interpreted like this:

        * ``"=<expression>"``: a Flows expression. The ``=`` is removed and the key is set as
          ``<name>.=``. Not allowed on top level state fields, which raises a
          ``FlowModifierException``, since Flows only supports expressions within Parameters.
        * ``"$.<path>"``: a JSON path, used as-is. The key is set as ``<name>.$``.
        * The name of a state in the flow: the path to that state's results,
          ``$.<State>.details.results``. The key is set as ``<name>.$``.
        * Any other string within Parameters: the name of a flow input, set as
          ``$.input.<value>``. The key is set as ``<name>.$``.
        * Any other string on a top level state field: static text, set as-is.
        * Numbers, booleans, lists and dicts: set as-is.

        Top level state fields never get a key suffix, Flows rejects them. Any existing key for
        the same name is replaced, whatever suffix it had (``<name>``, ``<name>.$``, ``<name>.=``).

        Examples, as modifiers on a compute state, with the key and value each one sets in the
        flow shown after the ``#``::

            {"endpoint_id": "compute_endpoint"}    # "endpoint_id.$": "$.input.compute_endpoint"
            {"payload": "$.MyFunc.details.results"}  # "payload.$": "$.MyFunc.details.results"
            {"payload": "OtherState"}              # "payload.$": "$.OtherState.details.results"
            {"task_group_id": "='grp-' + input.id"}  # "task_group_id.=": "'grp-' + input.id"
            {"ResultPath": "$.Custom"}             # "ResultPath": "$.Custom"
            {"WaitTime": 60}                       # "WaitTime": 60

        ``Parameters`` set to a dict is handled differently depending on the builder:

        * Tools with their own flow definition (the base ``FlowBuilder``): the dict is *merged*
          into the state's existing parameters, so only the parameters being changed are given.
          This is done by ``apply_modifier``, and never reaches this method.
        * Generated compute states: the dict *replaces* all of the state's Parameters, and is
          used as written, so it must include everything the state needs. Any other modifiers
          for the state, such as ``endpoint_id``, are applied after it whatever order they were
          given in, so they change the new parameters instead of being discarded.

        In both cases each key in the dict is written with its own suffix::

            {"Parameters": {"key.$": "$.path", "other.=": "1 + 2"}}

        :param item: The state, or dict within its Parameters, to modify in place
        :param mod_name: The name of the field to set, without any suffix
        :param mod_value: The value to set, interpreted as above
        :param flow_definition_reference: The full flow definition, used to find state names
        :raises FlowModifierException: if an expression is set on a top level state field
        :returns: ``item``
        """
        # Never share the caller's dicts and lists with the flow, later modifiers change them
        mod_value = copy.deepcopy(mod_value)
        top_level = mod_name in self.VALID_STATE_MODIFIERS
        is_expression = isinstance(mod_value, str) and mod_value.startswith("=")

        if is_expression:
            if top_level:
                raise FlowModifierException(
                    f'Class {self.tool}: Modifier "{mod_name}" is a top level state field and '
                    f'cannot be set to an expression ("{mod_value}"). Flows only supports '
                    "expressions within Parameters."
                )
            mod_value = mod_value[1:]
        elif isinstance(mod_value, str) and not mod_value.startswith("$."):
            if mod_value in flow_definition_reference["States"].keys():
                mod_value = self.get_state_result_path(mod_value)
            elif not top_level:
                mod_value = f"$.input.{mod_value}"

        # Remove duplicate keys, whichever suffix they were set with
        for duplicate_mod_key in (mod_name, f"{mod_name}.$", f"{mod_name}.="):
            if duplicate_mod_key in item.keys():
                item.pop(duplicate_mod_key)

        if is_expression:
            mod_name = f"{mod_name}.="
        elif (
            not top_level and isinstance(mod_value, str) and mod_value.startswith("$.")
        ):
            mod_name = f"{mod_name}.$"
        item[mod_name] = mod_value
        log.debug(f"Set modifier {mod_name} to {mod_value}")
        return item
