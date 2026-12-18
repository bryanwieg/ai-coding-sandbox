#!/usr/bin/env python3
"""Merge sweep and bot-branch upkeep of the CI workflows, run by ci-plan.

ci-plan imports this module; it never imports ci-plan. Each entry function
takes the parsed arguments and returns the exit status.
"""


def merge_sweep(args):
    return 0


def bot_branches(args):
    return 0
