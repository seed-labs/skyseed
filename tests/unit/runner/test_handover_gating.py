"""A handover gates its own instructions, not the whole batch.

The live 4c-2c run publishes 756 route instructions at T; four of them belong
to the handover intent.  Rejecting the intent must remove exactly those four.
"""
from skyseed.runner.plan_queue import gated_instructions


def test_adopted_decision_keeps_every_instruction():
    instructions = ["first", "handover", "last"]

    kept, withheld = gated_instructions(instructions, [(1, "h-1")], {"h-1": "adopted"})

    assert kept == instructions
    assert withheld == ()


def test_rejected_decision_withholds_only_the_marked_position():
    instructions = ["first", "handover", "last"]

    kept, withheld = gated_instructions(instructions, [(1, "h-1")], {"h-1": "rejected"})

    assert kept == ["first", "last"]
    # The withheld position refers to the planned list, so a receipt can name it.
    assert withheld == (1,)


def test_timeout_is_not_adoption():
    kept, withheld = gated_instructions(["only"], [(0, "h-1")], {"h-1": "timeout"})

    assert kept == [] and withheld == (0,)


def test_batches_without_marks_are_never_gated():
    kept, withheld = gated_instructions(["a", "b"], (), None)

    assert kept == ["a", "b"] and withheld == ()


def test_one_rejected_intent_does_not_withhold_another_ut():
    marked = [(0, "h-ut1"), (2, "h-ut2")]

    kept, withheld = gated_instructions(["a", "b", "c"], marked,
                                        {"h-ut1": "adopted", "h-ut2": "rejected"})

    assert kept == ["a", "b"]
    assert withheld == (2,)


def test_multiple_marks_keep_relative_order():
    kept, withheld = gated_instructions(["a", "b", "c", "d"], [(3, "h-1"), (1, "h-1")],
                                        {"h-1": "rejected"})

    assert kept == ["a", "c"]
    assert withheld == (1, 3)
