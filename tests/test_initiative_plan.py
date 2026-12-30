"""INI01. Pure planning rules, including deliberately incomplete drafts."""

import unittest
from workbench import initiative_plan as plan


def row(ident="one", **changes):
    return dict(dict(id=ident, title="Part " + ident, outcome="Output " + ident,
                     why="Separate user " + ident, ready="Inputs confirmed", verify="Meets contract"), **changes)


def draft(*items):
    return plan.normalize(dict(goal="Ship the service", checks=["Client and API agree"], items=list(items)))


class Plan(unittest.TestCase):
    def test_one_is_legal_and_an_empty_or_partial_draft_stays_editable(self):
        single = draft(row())
        self.assertEqual(list(plan.index(plan.approved(single))), ["one"])
        for bad in (draft(), draft(row(required=False)), draft(row(outcome=""))):
            with self.assertRaises(plan.Issue):
                plan.approved(bad)

    def test_deduplicate_by_outcome_not_a_small_count_limit(self):
        many = draft(*(row(str(i)) for i in range(24)))
        self.assertEqual(len(plan.approved(many)["items"]), 24)
        with self.assertRaisesRegex(plan.Issue, "duplicate") as raised:
            plan.approved(draft(row(), row("other", outcome="OUTPUT   one!")))
        self.assertEqual(raised.exception.nodes, ("one", "other"))
        task = "a" * 32
        with self.assertRaisesRegex(plan.Issue, "owner"):
            plan.approved(draft(row(task=task), row("other", task=task)))

    def test_cycle_missing_and_partial_selection(self):
        with self.assertRaisesRegex(plan.Issue, "cycle") as raised:
            plan.approved(draft(row(after=["two"]), row("two", after=["one"])))
        self.assertEqual(raised.exception.nodes, ("one", "two"))
        for bad in (draft(row(after=["other"])), draft(row(after=["two"]), row("two", selected=False))):
            with self.assertRaisesRegex(plan.Issue, "dependency"):
                plan.approved(bad)
        group = plan.approved(draft(row(), row("two", after=["one"]), row("three", selected=False)))
        self.assertEqual(plan.downstream(group, "one"), ["two"])
        with self.assertRaisesRegex(plan.Issue, "unlink"):
            plan.approved(draft(row()), group)

    def test_model_cannot_bind_a_task_or_request_other_rights(self):
        entry = dict(outcome="Contract", title="API", why="Consumer", ready="Agreed", verify="Works")
        for extra in (dict(task="a" * 32), dict(write=["file"]), dict(mode="agent"),
                      dict(executor="my-team"), dict(after=[True]), dict(after=[2])):
            with self.assertRaises(plan.Issue):
                plan.suggestions(dict(items=[dict(entry, **extra)], checks=[]))
        plan_rows = plan.suggestions(dict(items=[entry, dict(entry, after=[1])], checks=["Check"]))
        first, second = plan_rows["items"]
        self.assertEqual(second["after"], [first["id"]])
        self.assertEqual(first["mode"], "analysis")
        self.assertFalse(first["task"] or first["write"])
