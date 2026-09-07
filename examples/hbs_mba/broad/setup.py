"""Create the eight-model, focal-only discovery project. Makes no model calls."""

from pathlib import Path

from aivis.config import APIEngine, Brand, Config, Engines, Judge, Sampling, save_config
from aivis.prompts import import_csv
from aivis.store import Store


def main():
    root = Path(__file__).resolve().parent
    project = root / ".aivis"
    if project.exists():
        raise SystemExit("Project already exists; refusing to reset the saved study")
    project.mkdir()
    store = Store(project)
    config = Config(
        brand=Brand(name="Harvard Business School", aliases=["HBS", "Harvard", "Harvard MBA"]),
        competitors=[], sampling=Sampling(runs_per_prompt=1, max_tokens=8192),
        judge=Judge(model="gpt-4.1"),
        engines=Engines(api=[
            APIEngine(id="gpt-4.1"), APIEngine(id="gpt-4.1-mini"),
            APIEngine(id="claude-sonnet-4-6"), APIEngine(id="claude-haiku-4-5-20251001"),
            APIEngine(id="gemini-2.5-flash"), APIEngine(id="gemini-2.5-pro"),
            APIEngine(id="llama-3.3-70b", model="meta-llama/Llama-3.3-70B-Instruct-Turbo",
                      service="deep_infra"),
            APIEngine(id="qwen3-235b", model="Qwen/Qwen3-235B-A22B-Instruct-2507",
                      service="deep_infra"),
        ]),
    )
    with store.locked():
        store.initialize()
        save_config(project, config)
        import_csv(store, root.parent / "prompts.csv")
    print(f"Created {project}; run doctor and a filtered dry run before inference.")


if __name__ == "__main__":
    main()
