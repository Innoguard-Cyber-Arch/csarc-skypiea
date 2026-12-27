"""The ``topics`` command: the topic tree and the cards under each topic."""

import argparse

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.commands.base import (
    Command,
    Context,
    add_json_option,
)
from csarc_skypiea.topics import (
    TOPICS_FILE,
    TopicNode,
    TopicsView,
    load_topics,
    resolve_topics,
    topics_view,
)


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the topics arguments."""
    add_json_option(parser)


def run(ctx: Context, args: argparse.Namespace) -> int:
    """List the tree and the cards of each topic, then the unclassified."""
    tree = load_topics(ctx.notes)
    if tree is not None and tree.uses is not None:
        # Another workspace's tree is not mounted here yet, so the tree of
        # ``uses`` is not read; only this workspace's own topics show.
        ctx.err(
            f"WARNING: {TOPICS_FILE}: uses: workspace '{tree.uses}' is not "
            "read here; its topics are not listed."
        )
    cards = CardRepository(ctx.notes).load_valid()[0]
    view = topics_view(
        None if tree is None else resolve_topics(tree, None),
        [card.id for card in cards],
    )
    if args.json:
        ctx.json(view)
        return 0
    _print(ctx, view)
    return 0


def _print(ctx: Context, view: TopicsView) -> None:
    if not view.topics:
        ctx.out(f"NOTICE: No topics: add '{TOPICS_FILE}' to classify cards.")
    for topic in view.topics:
        _print_topic(ctx, topic, 0)
    noun = "card" if len(view.unclassified) == 1 else "cards"
    ctx.out(f"unclassified: {len(view.unclassified)} {noun}")
    for card in view.unclassified:
        ctx.out(f"  {card}")


def _print_topic(ctx: Context, topic: TopicNode, depth: int) -> None:
    pad = "  " * depth
    ctx.out(f"{pad}{topic.id}  {topic.name}")
    for card in topic.cards:
        ctx.out(f"{pad}  {card}")
    for child in topic.children:
        _print_topic(ctx, child, depth + 1)


COMMAND = Command(
    "topics", "list the topic tree and the cards in each topic", configure, run
)
