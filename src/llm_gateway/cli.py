"""Host operator interface. Secrets go through stdin or a single issuance response."""

import argparse
import asyncio
import json
import sys
from decimal import Decimal

from . import accounting, db, identity, maintenance, management, registry
from .config import Settings


async def main() -> None:
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers(dest="command", required=True)
    for operation in ("invite", "recover", "disable-account", "enable-account"):
        identity_command = subs.add_parser(operation)
        identity_command.add_argument("email")
        if operation == "invite":
            identity_command.add_argument("workspace")
    owner = subs.add_parser("owner")
    owner.add_argument("email")
    owner.add_argument("workspace")
    owner.add_argument("--model", action="append")
    new = subs.add_parser("register")
    new.add_argument("provider", choices=["gemini", "ollama"])
    new.add_argument("model")
    new.add_argument("alias")
    new.add_argument("--context", type=int, default=8192)
    new.add_argument("--text-only", action="store_true")
    new.add_argument("--task", action="append", default=[])
    new.add_argument("--cost-micros", type=int)
    issue = subs.add_parser("issue")
    issue.add_argument("name")
    issue.add_argument("models", nargs="+")
    issue.add_argument(
        "--policy",
        choices=["flexible", "local_only", "provider_restricted"],
        default="local_only",
    )
    issue.add_argument("--provider", action="append")
    issue.add_argument("--automatic", action="store_true")
    issue.add_argument("--max-cost-micros", type=int)
    issue.add_argument("--cross-provider", action="store_true")
    prune = subs.add_parser("prune-audit", allow_abbrev=False)
    prune.add_argument("workspace")
    prune.add_argument("--days", type=int, default=90)
    prune.add_argument("--limit", type=int, default=500)
    prune.add_argument("--apply", action="store_true")
    subs.add_parser("reconcile")
    for job in ("rollup", "cleanup", "expire"):
        command = subs.add_parser(job, allow_abbrev=False)
        command.add_argument("--application-id")
        command.add_argument(
            "--apply", action="store_true", help="Commit changes. Omit to preview."
        )
        if job != "rollup":
            command.add_argument("--limit", type=int, default=100)
    for action in ("enable", "disable"):
        switch = subs.add_parser(action)
        switch.add_argument("kind", choices=["model", "provider"])
        switch.add_argument("identifier")
    price = subs.add_parser("price")
    price.add_argument("model")
    price.add_argument("input_rate", type=Decimal)
    price.add_argument("output_rate", type=Decimal)
    subs.add_parser("history")
    subs.add_parser("revoke")
    args = parser.parse_args()
    engine = db.create_engine(Settings.from_env())
    factory = db.session_factory(engine)
    try:
        if args.command == "prune-audit":
            count = await maintenance.prune_audit(
                factory,
                workspace=args.workspace,
                days=args.days,
                limit=args.limit,
                apply=args.apply,
            )
            print(json.dumps({"dry_run": not args.apply, "count": count}))
        elif args.command == "invite":
            print(
                await identity.issue_code(factory, args.email, "invite", args.workspace)
            )
        elif args.command == "recover":
            print(await identity.issue_code(factory, args.email, "reset"))
        elif args.command in ("disable-account", "enable-account"):
            await identity.set_enabled(
                factory, args.email, args.command == "enable-account"
            )
        elif args.command in ("enable", "disable"):
            await registry.set_enabled(
                factory, args.kind, args.identifier, args.command == "enable"
            )
        elif args.command in ("rollup", "cleanup", "expire"):
            if args.command == "rollup":
                count = await maintenance.rollup(
                    factory, dry_run=not args.apply, application_id=args.application_id
                )
            else:
                maintenance_job = (
                    maintenance.cleanup
                    if args.command == "cleanup"
                    else maintenance.expire
                )
                count = await maintenance_job(
                    factory,
                    dry_run=not args.apply,
                    limit=args.limit,
                    application_id=args.application_id,
                )
            print(
                json.dumps(
                    {"job": args.command, "dry_run": not args.apply, "count": count}
                )
            )
        elif args.command == "owner":
            print(
                await management.create_owner(
                    factory,
                    args.email,
                    args.workspace,
                    tuple(args.model or ["mock/echo"]),
                )
            )
        elif args.command == "reconcile":
            print(await registry.reconcile(factory))
        elif args.command == "price":
            print(
                await accounting.price(
                    factory, args.model, args.input_rate, args.output_rate
                )
            )
        elif args.command == "register":
            await registry.register(
                factory,
                args.provider,
                args.model,
                args.alias,
                args.context,
                not args.text_only,
                tasks=tuple(args.task),
                cost_micros=args.cost_micros,
            )
        elif args.command == "issue":
            print(
                await registry.provision(
                    factory,
                    args.name,
                    args.models,
                    args.policy,
                    args.provider,
                    automatic=args.automatic,
                    cross_provider=args.cross_provider,
                    max_cost_micros=args.max_cost_micros,
                )
            )
        else:
            key = sys.stdin.readline().strip()
            if args.command == "history":
                print(
                    json.dumps(
                        await registry.history(factory, key), default=str, indent=2
                    )
                )
            else:
                await registry.revoke(factory, key)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001 - redact command line failures
        raise SystemExit(
            f"Operation failed ({type(exc).__name__}). Check settings, registration and key state."
        ) from None
