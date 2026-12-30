"""Independent offline failure controls for disposable CI Package convergence."""
from copy import deepcopy
import importlib.util
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("worker_ci_packages", ROOT / "scripts/ci_packages.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def fixture():
    value = deepcopy(m.manifests("configs/packages", "Package", m.PACKAGE_API, m.APPS)[0])
    value["metadata"].update(uid="owned-package-uid", generation=1)
    value["status"] = {"phase": "Ready", "observedGeneration": 1,
                       "conditions": [{"type": "Ready", "status": "True",
                                       "reason": "ReconciliationComplete"}]}
    return m.bind(value, value), value


def crd_fixture(group="peat.dev", kind="PeatNode", plural="peatnodes"):
    return {"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition",
            "metadata": {"name": plural + "." + group, "uid": "owned-crd-uid", "generation": 1},
            "spec": {"group": group, "scope": "Namespaced", "names": {"kind": kind, "plural": plural},
                     "versions": [{"name": "v1alpha1", "served": True, "storage": True}]},
            "status": {"conditions": [{"type": "Established", "status": "True"},
                                       {"type": "NamesAccepted", "status": "True"}]}}


class PeatAPI:
    def __init__(self):
        self.crd = crd_fixture()
        self.resources = {}
        self.calls = []
        self.create_calls = 0
        self.crd_reads = 0
        self.fail_create_at = None
        self.replace_resource = False
        self.replace_crd_at = None
        self.preexisting = None

    def __call__(self, deadline, *args, input_text=None):
        self.calls.append(args)
        if args[:2] == ("get", "customresourcedefinitions"):
            return json.dumps({"apiVersion": "v1", "kind": "List", "metadata": {}, "items": [self.crd]})
        if args[:2] == ("get", "customresourcedefinition"):
            self.crd_reads += 1
            value = deepcopy(self.crd)
            if self.replace_crd_at and self.crd_reads >= self.replace_crd_at:
                value["metadata"]["uid"] = "replacement-crd"
            return json.dumps(value)
        if args[:2] == ("get", "peatnodes.peat.dev"):
            if "--ignore-not-found" in args:
                return "peatnode/existing" if args[2] == self.preexisting else ""
            value = deepcopy(self.resources[args[2]])
            if self.replace_resource:
                value["metadata"]["uid"] = "replacement-resource"
            return json.dumps(value)
        if args[0] == "create":
            self.create_calls += 1
            if self.create_calls == self.fail_create_at:
                raise m.ownership.OwnershipError("synthetic admission denied")
            value = json.loads(input_text)
            value["metadata"].update(uid=value["metadata"]["name"] + "-uid", generation=1)
            self.resources[value["metadata"]["name"]] = value
            return json.dumps(value)
        raise AssertionError("Unexpected API call: " + repr(args))


class IndependentConvergenceTests(unittest.TestCase):
    def test_actual_six_manifest_inventory_and_ready_contract(self):
        resources = m.manifests("configs/packages", "Package", m.PACKAGE_API, m.APPS)
        self.assertEqual(len(resources), 6)
        self.assertEqual({v["metadata"]["name"] for v in resources},
                         {"szl-" + app for app in m.APPS})
        bound, current = fixture()
        self.assertTrue(m.package_ready(bound, current))

    def test_reason_alone_does_not_establish_readiness(self):
        bound, current = fixture()
        for status in ("False", "Unknown"):
            with self.subTest(status=status):
                current["status"]["conditions"][0]["status"] = status
                self.assertFalse(m.package_ready(bound, current))

    def test_missing_or_stale_observed_generation_never_accepts(self):
        bound, current = fixture()
        for observed in (None, 0, 2, True, "1"):
            with self.subTest(observed=observed):
                current["status"]["observedGeneration"] = observed
                self.assertFalse(m.package_ready(bound, current))

    def test_failed_or_removing_states_are_terminal_errors(self):
        bound, current = fixture()
        for phase in ("Failed", "Removing", "RemovalFailed", "invented"):
            with self.subTest(phase=phase):
                current["status"]["phase"] = phase
                with self.assertRaises(m.ownership.OwnershipError):
                    m.package_ready(bound, current)

    def test_duplicate_ready_conditions_reject_even_if_both_true(self):
        bound, current = fixture()
        for second in ("True", "False"):
            with self.subTest(second=second):
                current["status"]["conditions"] = [
                    {"type": "Ready", "status": "True"},
                    {"type": "Ready", "status": second}]
                with self.assertRaises(m.ownership.OwnershipError):
                    m.package_ready(bound, current)

    def test_bound_identity_generation_deletion_and_spec_changes_reject(self):
        bound, original = fixture()
        mutations = {
            "uid": lambda v: v["metadata"].update(uid="replacement"),
            "generation": lambda v: v["metadata"].update(generation=2),
            "boolean-generation": lambda v: v["metadata"].update(generation=True),
            "name": lambda v: v["metadata"].update(name="other"),
            "namespace": lambda v: v["metadata"].update(namespace="other"),
            "deleting": lambda v: v["metadata"].update(deletionTimestamp="2026-01-01T00:00:00Z"),
            "api": lambda v: v.update(apiVersion="uds.dev/v9"),
            "kind": lambda v: v.update(kind="Other"),
            "spec": lambda v: v["spec"].update(unexpected=True),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                current = deepcopy(original)
                mutate(current)
                with self.assertRaises(m.ownership.OwnershipError):
                    m.package_ready(bound, current)

    def test_complete_absence_preflight_precedes_every_create(self):
        resources = m.manifests("configs/packages", "Package", m.PACKAGE_API, m.APPS)
        calls = []
        def api(deadline, *args, input_text=None):
            calls.append(args[0])
            if args[0] == "get":
                self.assertNotIn("create", calls)
                return ""
            self.assertEqual(calls[:6], ["get"] * 6)
            obj = json.loads(input_text)
            obj["metadata"].update(uid=obj["metadata"]["name"] + "-uid", generation=1)
            return json.dumps(obj)
        with patch.object(m, "kubectl", side_effect=api), patch.object(m, "unchanged_crd"):
            result = m.create_absent(100, resources, crd_fixture("uds.dev", "Package", "packages"))
        self.assertEqual(len(result), 6)
        self.assertEqual(calls, ["get"] * 6 + ["create"] * 6)

    def test_last_preflight_collision_causes_zero_writes(self):
        resources = m.manifests("configs/packages", "Package", m.PACKAGE_API, m.APPS)
        with patch.object(m, "kubectl", side_effect=[""] * 5 + ["package/existing"]) as api, \
             patch.object(m, "unchanged_crd"):
            with self.assertRaises(m.ownership.OwnershipError):
                m.create_absent(100, resources, crd_fixture("uds.dev", "Package", "packages"))
        self.assertTrue(all(call.args[1] == "get" for call in api.call_args_list))

    def test_create_response_mutation_stops_remaining_creates(self):
        resources = m.manifests("configs/packages", "Package", m.PACKAGE_API, m.APPS)
        changed = deepcopy(resources[0])
        changed["metadata"].update(uid="fresh", generation=1)
        changed["spec"]["unexpected"] = True
        with patch.object(m, "kubectl", side_effect=[""] * 6 + [json.dumps(changed)]) as api, \
             patch.object(m, "unchanged_crd"):
            with self.assertRaises(m.ownership.OwnershipError):
                m.create_absent(100, resources, crd_fixture("uds.dev", "Package", "packages"))
        self.assertEqual(sum(call.args[1] == "create" for call in api.call_args_list), 1)

    def test_pending_then_ready_requires_a_new_full_read(self):
        bound, current = fixture()
        pending = deepcopy(current)
        pending["status"].update(phase="Retrying", observedGeneration=0)
        pending["status"]["conditions"][0]["status"] = "False"
        with patch.object(m, "kubectl", side_effect=[json.dumps(pending), json.dumps(current)]) as api, \
             patch.object(m, "guard"), patch.object(m.time, "monotonic", return_value=0), \
             patch.object(m.time, "sleep") as sleep:
            m.wait_packages(100, [bound])
        self.assertEqual(api.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_ready_response_after_deadline_is_rejected(self):
        bound, current = fixture()
        with patch.object(m, "kubectl", return_value=json.dumps(current)), \
             patch.object(m, "guard"), patch.object(m.time, "monotonic", return_value=101):
            with self.assertRaises(m.ownership.OwnershipError):
                m.wait_packages(100, [bound])

    def test_final_guard_failure_prevents_ready_acceptance(self):
        bound, current = fixture()
        with patch.object(m, "kubectl", return_value=json.dumps(current)), \
             patch.object(m, "guard", side_effect=m.ownership.OwnershipError("changed context")):
            with self.assertRaises(m.ownership.OwnershipError):
                m.wait_packages(100, [bound])

    def test_read_error_and_replacement_fail_without_retry(self):
        bound, current = fixture()
        replaced = deepcopy(current)
        replaced["metadata"]["uid"] = "replacement"
        for result in (m.ownership.OwnershipError("read denied"), json.dumps(replaced)):
            with self.subTest(result_type=type(result).__name__):
                with patch.object(m, "kubectl", side_effect=[result]) as api, \
                     patch.object(m.time, "sleep") as sleep:
                    with self.assertRaises(m.ownership.OwnershipError):
                        m.wait_packages(100, [bound])
                self.assertEqual(api.call_count, 1)
                sleep.assert_not_called()

    def test_kubectl_actual_wrapper_guards_before_and_after(self):
        calls = []
        def command(deadline, *args, input_text=None):
            calls.append((args, input_text))
            return "synthetic API result" if args[0] == "kubectl" else ""
        with patch.object(m, "command", side_effect=command), \
             patch.object(m.time, "monotonic", return_value=0):
            self.assertEqual(m.kubectl(100, "create", "-f", "-", input_text="synthetic"),
                             "synthetic API result")
        self.assertEqual([args[0] for args, _ in calls], [sys.executable, "kubectl", sys.executable])
        self.assertEqual(calls[1][1], "synthetic")

    def test_actual_wrapper_pre_guard_failure_has_no_api_effect(self):
        with patch.object(m, "command", side_effect=m.ownership.OwnershipError("guard denied")) as command:
            with self.assertRaises(m.ownership.OwnershipError):
                m.kubectl(100, "create", "-f", "-")
        self.assertEqual(command.call_count, 1)
        self.assertEqual(command.call_args.args[1], sys.executable)

    def test_actual_wrapper_post_guard_failure_rejects_api_success(self):
        with patch.object(m, "command", side_effect=["", "API succeeded", m.ownership.OwnershipError("guard changed")]), \
             patch.object(m.time, "monotonic", return_value=0):
            with self.assertRaises(m.ownership.OwnershipError):
                m.kubectl(100, "create", "-f", "-")

    def test_process_timeout_is_bounded_by_remaining_budget(self):
        completed = subprocess.CompletedProcess(["kubectl"], 0, "ok", "")
        with patch.object(m.time, "monotonic", side_effect=[99.75, 99.9]), \
             patch.object(m.subprocess, "run", return_value=completed) as run:
            self.assertEqual(m.command(100, "kubectl", "get"), "ok")
        self.assertEqual(run.call_args.kwargs["timeout"], 0.25)

    def test_nonzero_command_error_does_not_echo_output_or_stderr(self):
        completed = subprocess.CompletedProcess(["kubectl"], 1, "SYNTHETIC_PRIVATE_BODY", "SYNTHETIC_PRIVATE_ERROR")
        with patch.object(m.time, "monotonic", return_value=0), \
             patch.object(m.subprocess, "run", return_value=completed):
            with self.assertRaises(m.ownership.OwnershipError) as caught:
                m.command(100, "kubectl", "get")
        self.assertNotIn("SYNTHETIC_PRIVATE", str(caught.exception))

    def test_confirmed_peat_absence_is_explicitly_unqualified_without_writes(self):
        output = io.StringIO()
        with patch.object(m, "kubectl", return_value=json.dumps({"apiVersion": "v1", "kind": "List", "metadata": {}, "items": []})) as api, \
             patch.object(m, "guard"), patch.object(m.time, "monotonic", return_value=0), contextlib.redirect_stdout(output):
            m.peat()
        self.assertEqual(api.call_count, 1)
        self.assertIn("UNQUALIFIED", output.getvalue())
        self.assertIn("absent", output.getvalue())
        self.assertNotIn("Ready", output.getvalue())

    def test_denied_or_malformed_discovery_never_uses_absence_path(self):
        invalid = [m.ownership.OwnershipError("discovery denied"), "not-json", "{}",
                   json.dumps({"apiVersion": "v1", "kind": "List", "metadata": {}, "items": {}}),
                   json.dumps({"apiVersion": "v1", "kind": "List", "metadata": {}, "items": ["malformed"]})]
        for response in invalid:
            with self.subTest(response_type=type(response).__name__):
                output = io.StringIO()
                with patch.object(m, "kubectl", side_effect=[response]) as api, patch.object(m, "guard"), \
                     patch.object(m.time, "monotonic", return_value=0), contextlib.redirect_stdout(output):
                    with self.assertRaises((m.ownership.OwnershipError, ValueError)):
                        m.peat()
                self.assertEqual(api.call_count, 1)
                self.assertNotIn("UNQUALIFIED", output.getvalue())

    def test_peat_present_contract_errors_fail_before_writes(self):
        changes = {
            "unserved": lambda v: v["spec"]["versions"][0].update(served=False),
            "wrong-version": lambda v: v["spec"]["versions"][0].update(name="v9"),
            "unestablished": lambda v: v["status"]["conditions"][0].update(status="False"),
            "deleting": lambda v: v["metadata"].update(deletionTimestamp="2026-01-01T00:00:00Z"),
            "scope": lambda v: v["spec"].update(scope="Cluster"),
            "kind": lambda v: v["spec"]["names"].update(kind="Other"),
            "group": lambda v: v["spec"].update(group="other.dev"),
        }
        for name, change in changes.items():
            with self.subTest(name=name):
                api = PeatAPI()
                change(api.crd)
                with patch.object(m, "kubectl", side_effect=api), patch.object(m, "guard"), \
                     patch.object(m.time, "monotonic", return_value=0):
                    with self.assertRaises(m.ownership.OwnershipError):
                        m.peat()
                self.assertEqual(api.create_calls, 0)

    def test_duplicate_peat_crd_is_ambiguous_not_absent(self):
        response = json.dumps({"apiVersion": "v1", "kind": "List", "metadata": {}, "items": [crd_fixture(), crd_fixture()]})
        with patch.object(m, "kubectl", return_value=response) as api, patch.object(m, "guard"), \
             patch.object(m.time, "monotonic", return_value=0):
            with self.assertRaises(m.ownership.OwnershipError):
                m.peat()
        self.assertEqual(api.call_count, 1)

    def test_present_peat_admission_stays_unqualified_and_rechecks_crd(self):
        api = PeatAPI()
        output = io.StringIO()
        with patch.object(m, "kubectl", side_effect=api), patch.object(m, "guard"), \
             patch.object(m.time, "monotonic", return_value=0), contextlib.redirect_stdout(output):
            m.peat()
        self.assertEqual(api.create_calls, 5)
        self.assertEqual(api.crd_reads, 6)
        self.assertIn("UNQUALIFIED", output.getvalue())
        self.assertIn("admitted", output.getvalue())
        self.assertNotIn("Ready", output.getvalue())
        kinds = [args[0] for args in api.calls]
        self.assertEqual(kinds[:6], ["get"] * 6)
        for i, args in enumerate(api.calls):
            if args[0] == "create":
                self.assertEqual(api.calls[i - 1][:2], ("get", "customresourcedefinition"))

    def test_peat_admission_failure_stops_without_success_message(self):
        api = PeatAPI()
        api.fail_create_at = 2
        output = io.StringIO()
        with patch.object(m, "kubectl", side_effect=api), patch.object(m, "guard"), \
             patch.object(m.time, "monotonic", return_value=0), contextlib.redirect_stdout(output):
            with self.assertRaises(m.ownership.OwnershipError):
                m.peat()
        self.assertEqual(api.create_calls, 2)
        self.assertEqual(len(api.resources), 1)
        self.assertNotIn("UNQUALIFIED", output.getvalue())

    def test_peat_preexisting_last_object_prevents_all_creation(self):
        api = PeatAPI()
        api.preexisting = "szl-sentra"
        with patch.object(m, "kubectl", side_effect=api), patch.object(m, "guard"), \
             patch.object(m.time, "monotonic", return_value=0):
            with self.assertRaises(m.ownership.OwnershipError):
                m.peat()
        self.assertEqual(api.create_calls, 0)

    def test_peat_replaced_resource_or_crd_is_not_accepted(self):
        for scenario in ("resource", "pre-create-crd", "final-crd"):
            with self.subTest(scenario=scenario):
                api = PeatAPI()
                api.replace_resource = scenario == "resource"
                api.replace_crd_at = {"pre-create-crd": 2, "final-crd": 6}.get(scenario)
                output = io.StringIO()
                with patch.object(m, "kubectl", side_effect=api), patch.object(m, "guard"), \
                     patch.object(m.time, "monotonic", return_value=0), contextlib.redirect_stdout(output):
                    with self.assertRaises(m.ownership.OwnershipError):
                        m.peat()
                self.assertEqual(api.create_calls, 1 if scenario == "pre-create-crd" else 5)
                self.assertNotIn("UNQUALIFIED", output.getvalue())

    def test_peat_absence_final_guard_failure_does_not_report_unqualified(self):
        output = io.StringIO()
        with patch.object(m, "kubectl", return_value=json.dumps({"apiVersion": "v1", "kind": "List", "metadata": {}, "items": []})), \
             patch.object(m, "guard", side_effect=[None, m.ownership.OwnershipError("context changed")]), \
             patch.object(m.time, "monotonic", return_value=0), contextlib.redirect_stdout(output):
            with self.assertRaises(m.ownership.OwnershipError):
                m.peat()
        self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
