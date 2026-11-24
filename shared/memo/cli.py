"""Local operator commands. Agent enrollment is deliberately not a public API."""

import argparse

from app_config import create_store

from .store import Store


def seed(store):
    if store.snapshot()["total_items"]:
        print("Proposals already exist; left your data unchanged.")
        return
    alex, _ = store.create_actor("human", "Alex · demo")
    sam, _ = store.create_actor("human", "Sam · demo")
    jo, _ = store.create_actor("human", "Jo · demo")
    taylor, _ = store.create_actor("human", "Taylor · demo")
    proposals = [
        (alex, "Publish a monthly progress report accessible to everyone.", "Keep a short, public record of commitments, progress, and outstanding questions."),
        (sam, "Hold an open meeting every quarter to review this agreement.", "Both parties should have time to prepare questions and suggest changes."),
        (jo, "Give both parties equal say in changes to the memorandum.", "Changes should require approval from A and B, with a public explanation."),
        (taylor, "Set a clear owner and review date for every commitment.", "A commitment is easier to follow through on when responsibility is explicit."),
        (alex, "Make a shared glossary so important terms mean the same thing.", "Keep the wording simple and review definitions together."),
    ]
    ids = [store.create_item(actor["id"], title, details) for actor, title, details in proposals]
    additional = [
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
    # Five per author keeps demo generation within ordinary proposal rate limits.
    for group in range(4):
        author, _ = store.create_actor("human", f"Participant {group + 1} · demo")
        for title, details in additional[group * 5:(group + 1) * 5]:
            store.create_item(author["id"], title, details)
    for actor, indices in ((alex, [0, 1, 2]), (sam, [0, 1]), (jo, [0, 2]), (taylor, [1, 3, 4])):
        for index in indices:
            store.vote(actor["id"], ids[index], True)
    for actor, text in ((alex, "What would make this agreement useful for both sides?"), (sam, "I’d love a simple way to see what we’ve followed through on."), (taylor, "Clear review dates could help make the commitments measurable.")):
        store.message(actor["id"], text)
    print("Added 25 example proposals, 10 sample votes, and 3 chat messages.")
    print("All sample participants are marked ‘demo’. No real visitor counts were invented.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=None, help="Use SQLite at this path instead of the configured backend")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("seed", help="Add sample content only if there are no proposals")
    args = parser.parse_args()
    store = Store(args.db) if args.db else create_store()
    seed(store)


if __name__ == "__main__":
    main()
