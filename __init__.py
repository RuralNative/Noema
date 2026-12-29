"""Noema's native Hermes entry point. Registration performs no I/O or setup."""


def register(ctx):
    from .hermes_setup import configure_parser, run

    def handler(args):
        return run(ctx, args)

    ctx.register_cli_command("noema", "Set up and operate a local Noema vault", configure_parser, handler)

    from .hermes_recall import recall_hook

    ctx.register_hook("pre_llm_call", recall_hook(ctx))
