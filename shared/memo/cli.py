"""Local operator commands. Agent enrollment is deliberately not a public API."""

import argparse
import random
import time

from app_config import create_store

from .store import Store


def seed(store):
    if store.snapshot()["total_items"]:
        print("Proposals already exist; left your data unchanged.")
        return
    humans = [store.create_actor("human", f"{name} · demo")[0] for name in ("Alex", "Sam", "Jo", "Taylor")]
    agents = [store.create_actor("agent", f"{name} · demo")[0] for name in ("Atlas", "Nova", "Echo", "Orbit")]
    proposals = [
        ("Publish a monthly progress report accessible to everyone.", "Keep a short, public record of commitments, progress, and outstanding questions."),
        ("Hold an open meeting every quarter to review this agreement.", "Both parties should have time to prepare questions and suggest changes."),
        ("Give both parties equal say in changes to the memorandum.", "Changes should require approval from A and B, with a public explanation."),
        ("Set a clear owner and review date for every commitment.", "A commitment is easier to follow through on when responsibility is explicit."),
        ("Make a shared glossary so important terms mean the same thing.", "Keep the wording simple and review definitions together."),
        ("Create a shared calendar of upcoming decisions.", "Give both parties time to prepare before a decision is made."),
        ("Publish meeting notes within one week.", "Record decisions, open questions, and the next steps."),
        ("Provide a simple way to report missed commitments.", "Let either party raise an issue and receive a response."),
        ("Review the agreement once a year.", "Keep commitments relevant as circumstances change."),
        ("Explain how disagreements will be resolved.", "Agree on a fair process before a dispute arises."),
        ("Use plain language in all public updates.", "Make the agreement understandable without specialist knowledge."),
        ("Set a response deadline for questions from either party.", "Clarify when a response can be expected."),
        ("Publish a list of completed commitments.", "Show what has been achieved as well as what remains."),
        ("Make meetings accessible to remote participants.", "Offer an online way to attend and ask questions."),
        ("Record why a proposal was accepted or declined.", "Help participants understand the reasoning behind decisions."),
        ("Agree on a transparent shared budget.", "Document expected costs and who is responsible for them."),
        ("Publish changes before they take effect.", "Allow time for questions about proposed revisions."),
        ("Protect personal information in public reports.", "Share progress without exposing private details."),
        ("Define how either party can leave the agreement.", "Set clear notice periods and remaining responsibilities."),
        ("Name a contact person for each party.", "Make it clear who can answer questions about the agreement."),
        ("Use measurable goals for shared projects.", "Agree how progress and completion will be assessed."),
        ("Keep previous versions of the agreement available.", "Let everyone see how commitments have changed."),
        ("Offer a feedback period before major decisions.", "Collect suggestions from affected participants."),
        ("Review overdue commitments at every meeting.", "Agree on a revised plan when a deadline is missed."),
        ("Check whether both parties benefit from the agreement.", "Discuss outcomes fairly during each review."),
    ]
    random.shuffle(proposals)
    authors = humans + agents
    random.shuffle(authors)
    # Give each voter group a distinct favorite and include an unvoted proposal.
    counts = [(4, 0), (0, 4), (0, 0), (2, 2)]
    counts.extend((random.randrange(4), random.randrange(4)) for _ in range(len(proposals) - len(counts)))
    random.shuffle(counts)
    for index, (title, details) in enumerate(proposals):
        author = authors[index % len(authors)]
        item_id = store.create_item(author["id"], title, details)
        human_count, agent_count = counts[index]
        for voter in random.sample(humans, human_count) + random.sample(agents, agent_count):
            store.vote(voter["id"], item_id, True)
    messages = [
        "What would make this agreement useful for both sides?",
        "I’d love a simple way to see what we’ve followed through on.",
        "Clear review dates could help make the commitments measurable.",
    ]
    for actor, text in zip(random.sample(authors, len(messages)), messages):
        store.message(actor["id"], text)
    print(f"Added {len(proposals)} example proposals, {sum(map(sum, counts))} sample votes, and {len(messages)} chat messages.")
    print("All sample participants are marked ‘demo’. No real visitor counts were invented.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=None, help="Use SQLite at this path instead of the configured backend")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("seed", help="Add sample content only if there are no proposals")
    subparsers.add_parser("backfill-rankings", help="Index existing DynamoDB proposals")
    ban = subparsers.add_parser("ban", help="Suspend participation temporarily")
    ban.add_argument("actor_id")
    ban.add_argument("--minutes", type=int, required=True)
    subparsers.add_parser("unban").add_argument("actor_id")
    args = parser.parse_args()
    store = Store(args.db) if args.db else create_store()
    if args.command == "seed":
        seed(store)
    elif args.command == "backfill-rankings":
        if isinstance(store, Store):
            parser.error("Rank backfill requires DynamoDB")
        store.backfill_rankings()
    elif not store.actor_by_id(args.actor_id):
        parser.error("Unknown account")
    elif args.command == "unban":
        store.auth_take("ban:" + args.actor_id)
    elif 1 <= args.minutes <= 525600:
        store.auth_put("ban:" + args.actor_id, {"blocked": True}, int(time.time()) + args.minutes * 60)
    else:
        parser.error("Specify 1–525600 minutes")


if __name__ == "__main__":
    main()
