"""Render bench-paired.py results without pooling separate experiments.

Requires matplotlib. Example:
  python plot-paired.py confirmation.json --output-dir report

The HTML embeds its PNG figures. SVG figures and copies of the raw JSON files
are also saved beside it. Verdicts come from the benchmark, not the charts.
"""

import argparse
import base64
import hashlib
import html
import json
import math
import pathlib
import shutil
import textwrap


COLORS = {"baseline": "#355b87", "candidate": "#009485", "invalid": "#bb3a3a", "neutral": "#b57618"}


def escaped(value):
    return html.escape(str(value))


def finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def status(row, stage, corrected_p):
    if row.get("analysis_status") == "descriptive_only_after_interruption":
        return "REPRISE: DESCRIPTIF UNIQUEMENT", COLORS["neutral"]
    if not row.get("timing_observation_continuous", True):
        return "MESURE INTERROMPUE", COLORS["invalid"]
    if not row.get("valid_counts_and_context", False):
        return "INVALIDE: comptes ou contexte", COLORS["invalid"]
    if not row.get("paired_outputs_equal", False):
        return "SORTIES DIFFERENTES", COLORS["invalid"]
    if not row.get("outputs_stable_within_each_version", False):
        return "SORTIES INSTABLES", COLORS["invalid"]
    if not row.get("all_planned_pairs_present", False) or not row.get("all_server_runs_completed", False):
        return "EXPERIENCE INCOMPLETE", COLORS["neutral"]
    if stage != "confirmation":
        return "PILOTE: exploratoire", COLORS["baseline"]
    if row.get("throughput_improvement_supported", False) and corrected_p <= 0.05:
        return "Critere de gain satisfait", COLORS["candidate"]
    return "Gain non etabli", COLORS["neutral"]


def load_experiments(paths, labels, family_size=None):
    experiments = []
    entries = []
    for index, path in enumerate(paths):
        record = json.loads(path.read_text(encoding="utf-8-sig"))
        plan = record["plan"]
        experiment = {
            "path": path, "label": labels[index] if labels else path.stem,
            "record": record, "plan": plan, "stage": plan["settings"]["stage"],
            "model": pathlib.PureWindowsPath(plan["model"]["path"]).name,
        }
        experiments.append(experiment)
        indexed = {}
        for run in record["runs"]:
            key = (run["pair_id"], run["version"])
            if key in indexed:
                raise ValueError(f"{path}: duplicate run {key}")
            indexed[key] = {batch["case_id"]: batch for batch in run["batches"]}
        for row in record.get("summary", []):
            metric = row.get("metrics", {}).get("tokens_per_second")
            if not metric:
                continue
            pairs = []
            for pair in plan["pairs"]:
                sides = [indexed.get((pair["id"], version), {}).get(row["case_id"]) for version in ("baseline", "candidate")]
                if all(side is not None for side in sides):
                    pairs.append((pair, *sides))
            if len(pairs) != row["pairs"]:
                raise ValueError(f"{path}: summary and raw pair counts differ")
            values = [metric["geometric_mean_ratio"], *metric["bootstrap_interval"]]
            if not all(finite(value) and value > 0 for value in values):
                raise ValueError(f"{path}: invalid throughput ratio or interval")
            entry = {"experiment": experiment, "row": row, "metric": metric, "pairs": pairs}
            entry["label"] = f"{experiment['label']} | {row['concurrency']} session(s)"
            entries.append(entry)
    if not entries:
        raise ValueError("no complete measured pairs with a summary; finish or summarize the benchmark first")
    family_size = family_size or sum(len(experiment["plan"]["cases"]) for experiment in experiments)
    if family_size < len(entries):
        raise ValueError("family size cannot be smaller than the number of displayed comparisons")
    for entry in entries:
        entry["family_size"] = family_size
        entry["corrected_p"] = min(1.0, family_size * entry["metric"]["sign_test"]["one_sided_p_value"])
        entry["status"], entry["color"] = status(entry["row"], entry["experiment"]["stage"], entry["corrected_p"])
    return experiments, entries


def save_figure(figure, output_dir, name):
    for extension in ("png", "svg"):
        figure.savefig(output_dir / f"{name}.{extension}", dpi=170, facecolor="white", bbox_inches="tight")


def paired_chart(plt, entries, output_dir):
    columns = min(2, len(entries))
    rows = math.ceil(len(entries) / columns)
    figure, axes = plt.subplots(rows, columns, figsize=(7.1 * columns, 4.5 * rows), squeeze=False, layout="constrained")
    for axis, entry in zip(axes.flat, entries):
        pairs = entry["pairs"]
        for pair, before, after in pairs:
            x = pair["id"] + 1
            axis.plot([x - 0.11, x + 0.11], [before["tokens_per_second"], after["tokens_per_second"]], color="#aab5bd", linewidth=1.4, zorder=1)
        for offset, side, version, label in ((-0.11, 1, "baseline", "A - reference"), (0.11, 2, "candidate", "B - candidate")):
            axis.scatter([pair[0]["id"] + 1 + offset for pair in pairs], [pair[side]["tokens_per_second"] for pair in pairs], color=COLORS[version], s=42, label=label, zorder=3)
        axis.set_xticks([pair[0]["id"] + 1 for pair in pairs])
        axis.set_xlabel("Paire chronologique (ordre A/B aleatoire)")
        axis.set_ylabel("Debit du lot (tokens/s)")
        axis.set_title(textwrap.fill(entry["label"], 65) + "\n" + entry["status"], loc="left", fontsize=11)
        axis.legend(frameon=False, fontsize=9)
        axis.grid(axis="y", color="#e1e7ed")
        axis.set_axisbelow(True)
    for axis in list(axes.flat)[len(entries):]:
        axis.set_visible(False)
    figure.suptitle("Toutes les paires mesurees\nChaque segment relie les deux executions d'une meme paire", fontsize=15, fontweight="bold")
    save_figure(figure, output_dir, "paired-throughput")
    plt.close(figure)


def gain_chart(plt, entries, output_dir):
    figure, axis = plt.subplots(figsize=(13.3, 2.0 + 1.15 * len(entries)), layout="constrained")
    for index, entry in enumerate(entries):
        metric = entry["metric"]
        low, high = [(value - 1) * 100 for value in metric["bootstrap_interval"]]
        gain = (metric["geometric_mean_ratio"] - 1) * 100
        axis.plot([low, high], [index, index], color=entry["color"], linewidth=2.5)
        axis.plot([low, high], [index, index], "|", color=entry["color"], markersize=12)
        axis.scatter([gain], [index], color=entry["color"], s=65, zorder=3)
        axis.annotate(f"{gain:+.1f}%  [{low:+.1f}; {high:+.1f}]% | IC {metric['interval_coverage'] * 100:g}%", (gain, index), xytext=(0, 15), textcoords="offset points", ha="center", fontsize=9)
    labels = [textwrap.fill(entry["label"], 43) + f"\n{entry['status']} | n={entry['row']['pairs']}" for entry in entries]
    axis.set_yticks(range(len(entries)), labels)
    axis.set_ylim(len(entries) - 0.5, -0.7)
    axis.axvline(0, color="#263747", linewidth=1, linestyle="--")
    axis.margins(x=0.2)
    axis.grid(axis="x", color="#e1e7ed")
    axis.set_axisbelow(True)
    axis.set_xlabel("Variation du debit B/A (%) - a droite : plus rapide")
    axis.set_title("Gain geometrique des rapports apparies et intervalle bootstrap\nLes experiences restent separees. Un pilote ne confirme aucun gain.", loc="left", fontsize=14, pad=28)
    save_figure(figure, output_dir, "paired-gain")
    plt.close(figure)


def descriptive_chart(plt, entries, output_dir):
    figure, axes = plt.subplots(1, 2, figsize=(14, 2.0 + 0.95 * len(entries)), layout="constrained")
    labels = [textwrap.fill(entry["label"], 34) + "\n" + entry["status"] for entry in entries]
    for side, version in enumerate(("baseline", "candidate")):
        offset = -0.16 if side == 0 else 0.16
        for index, entry in enumerate(entries):
            values = entry["row"]["versions"][version]
            y = index + offset
            p50, p95 = values.get("ttft_p50_ms"), values.get("ttft_p95_ms")
            if finite(p50) and finite(p95):
                axes[0].plot([p50, p95], [y, y], color=COLORS[version], linewidth=1.4)
                axes[0].scatter([p50], [y], color=COLORS[version], s=32)
                axes[0].scatter([p95], [y], color=COLORS[version], marker="|", s=55)
            memory = values.get("sampled_peak_private_commit_bytes")
            if finite(memory):
                axes[1].barh(y, memory / (1024 ** 2), height=0.27, color=COLORS[version], alpha=0.9)
                axes[1].annotate(f"{memory / (1024 ** 2):.0f}", (memory / (1024 ** 2), y), xytext=(4, 0), textcoords="offset points", va="center", fontsize=9)
            else:
                axes[1].text(0, y, "Non mesure", color=COLORS[version], va="center", fontsize=9)
    for axis in axes:
        axis.set_yticks(range(len(entries)), labels)
        axis.set_ylim(len(entries) - 0.55, -0.55)
        axis.set_xlim(left=0)
        axis.grid(axis="x", color="#e1e7ed")
        axis.set_axisbelow(True)
    axes[0].set_title("Premier token : mediane (point) et p95 (trait)", loc="left", fontsize=11)
    axes[0].set_xlabel("TTFT en ms - plus bas : mieux")
    axes[1].set_title("Pic prive echantillonne pendant la mesure", loc="left", fontsize=11)
    axes[1].set_xlabel("Memoire privee engagee (MiB) - plus bas : mieux")
    axes[1].margins(x=0.2)
    from matplotlib.lines import Line2D
    figure.legend(handles=[Line2D([0], [0], color=COLORS[version], linewidth=5, label=label) for version, label in (("baseline", "A - reference"), ("candidate", "B - candidate"))], loc="outside lower center", ncols=2, frameon=False)
    figure.suptitle("Latence et memoire : mesures descriptives\nAucun intervalle de confiance sur les quantiles ou pics affiches", fontsize=14, fontweight="bold")
    save_figure(figure, output_dir, "paired-latency-memory")
    plt.close(figure)


def number(value, digits=2):
    return f"{value:.{digits}f}" if finite(value) else "n/d"


def write_html(experiments, entries, output_dir):
    sections = []
    for filename, title in (("paired-gain", "Gain et incertitude"), ("paired-throughput", "Mesures individuelles"), ("paired-latency-memory", "Latence et memoire")):
        data = base64.b64encode((output_dir / f"{filename}.png").read_bytes()).decode("ascii")
        sections.append(f'<section><h2>{title}</h2><img alt="{title}" src="data:image/png;base64,{data}"><p><a href="{filename}.svg">Figure SVG</a> | <a href="{filename}.png">Figure PNG</a></p></section>')
    rows = []
    for entry in entries:
        row, metric = entry["row"], entry["metric"]
        gain = (metric["geometric_mean_ratio"] - 1) * 100
        interval = " ; ".join(f"{(value - 1) * 100:+.2f}%" for value in metric["bootstrap_interval"])
        versions = row["versions"]
        cells = [entry["label"], entry["experiment"]["stage"], row["pairs"], number(versions["baseline"]["median_tokens_per_second"]), number(versions["candidate"]["median_tokens_per_second"]), f"{gain:+.2f}%", f"[{interval}] ({metric['interval_coverage'] * 100:g}%)", number(entry["corrected_p"], 5), entry["status"]]
        rows.append("<tr>" + "".join(f"<td>{escaped(cell)}</td>" for cell in cells) + "</tr>")
    table = '<div class="scroll"><table><thead><tr>' + "".join(f"<th>{heading}</th>" for heading in ("Experience / sessions", "Phase", "Paires", "A mediane t/s", "B mediane t/s", "Gain geometrique", "Intervalle bootstrap", "p corrige (famille)", "Verdict du protocole")) + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
    details = []
    raw_dir = output_dir / "raw"
    raw_dir.mkdir(exist_ok=True)
    for experiment in experiments:
        path, plan = experiment["path"], experiment["plan"]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        target = raw_dir / f"{digest[:12]}-{path.name}"
        if path.resolve() != target.resolve():
            shutil.copyfile(path, target)
        settings = plan["settings"]
        description = f"{experiment['model']} | {settings['tokens']} tokens/sortie | {settings['threads']} threads | {settings['slots']} slots | contexte {settings['context']} | {settings['warmups']} chauffe(s)/cas"
        checks = [{key: value for key, value in entry["row"].items() if key not in ("versions", "metrics")} for entry in entries if entry["experiment"] is experiment]
        provenance = {"plan": plan, "checks": checks, "platform": experiment["record"].get("platform"), "benchmark_script_sha256": experiment["record"].get("script_sha256"), "completed": experiment["record"].get("completed"), "error": experiment["record"].get("error"), "notes": experiment["record"].get("notes", [])}
        details.append(f'<details><summary>{escaped(experiment["label"])} - protocole, controles et provenance</summary><p>{escaped(description)}</p><p><a href="raw/{escaped(target.name)}">Donnees JSON completes</a> | SHA256: <code>{digest}</code></p><pre>{escaped(json.dumps(provenance, indent=2, ensure_ascii=True))}</pre></details>')
    document = f"""<!doctype html>
<html lang="fr"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>llama-server - comparaison appariee</title>
<style>
body{{font:16px/1.55 system-ui,sans-serif;color:#203344;background:#f3f6fa;margin:0}}main{{max-width:1400px;margin:auto;padding:32px}}h1{{font-size:32px;line-height:1.2}}h2{{font-size:22px}}section,details,.intro{{background:white;padding:24px;margin:24px 0;border:1px solid #dde4ed;border-radius:10px}}img{{display:block;width:100%;height:auto}}a{{color:#205886}}table{{border-collapse:collapse;min-width:100%;font-size:14px}}td,th{{text-align:left;padding:12px;border-bottom:1px solid #dde4ed}}th{{background:#eaf0f6}}.scroll{{overflow:auto}}pre{{white-space:pre-wrap;word-break:break-word;font-size:12px}}code{{word-break:break-all}}summary{{cursor:pointer;font-weight:600}}.note{{color:#536878}}@media(max-width:700px){{main{{padding:12px}}section,details,.intro{{padding:14px}}}}
</style><main><h1>llama-server : comparaison appariee</h1>
<div class="intro"><p>A = reference ; B = candidate. Chaque paire compare deux processus frais avec le meme modele, les memes prompts et le meme nombre de tokens. Les arguments exacts figurent dans les donnees.</p>
<p>Le debit couvre la requete complete, premier token inclus. Le gain est la moyenne geometrique des rapports B/A ; il n'est pas le rapport des medianes affichees. Les intervalles bootstrap sont ceux du protocole, avec correction entre cas du meme plan. Les fichiers fournis ne sont pas fusionnes.</p>
<p>Le verdict applique aussi une correction de Bonferroni du test des signes sur {entries[0]['family_size']} comparaisons. Un gain necessite p corrige &lt;= 0,05 en plus des controles du protocole. Une serie reprise apres interruption reste descriptive.</p>
<p class="note">Un pilote reste exploratoire, meme si son intervalle est positif. Des sorties differentes, instables ou des paires manquantes empechent une confirmation. Un intervalle ne supprime pas les effets possibles de temperature, de charge externe ou de protocole. Les TTFT sont regroupes sur les requetes ; les pics memoire sont echantillonnes, hors chargement et chauffe.</p></div>
{table}{''.join(sections)}<h2>Reproduction et donnees sources</h2>{''.join(details)}</main></html>
"""
    (output_dir / "index.html").write_text(document, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("inputs", type=pathlib.Path, nargs="+")
    parser.add_argument("--output-dir", type=pathlib.Path, required=True)
    parser.add_argument("--labels", nargs="+", help="One short experiment label per input JSON, in the same order")
    parser.add_argument("--family-size", type=int, help="Number of declared comparisons for sign-test correction; defaults to all planned cases in the input files")
    args = parser.parse_args()
    if args.labels and len(args.labels) != len(args.inputs):
        parser.error("--labels must have one label per input file")
    try:
        if args.family_size is not None and args.family_size <= 0:
            raise ValueError("family size must be positive")
        experiments, entries = load_experiments(args.inputs, args.labels, args.family_size)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#b5c1ce", "text.color": "#203344", "axes.labelcolor": "#203344", "xtick.color": "#536878", "ytick.color": "#536878", "svg.fonttype": "none"})
    args.output_dir.mkdir(parents=True, exist_ok=True)
    paired_chart(plt, entries, args.output_dir)
    gain_chart(plt, entries, args.output_dir)
    descriptive_chart(plt, entries, args.output_dir)
    write_html(experiments, entries, args.output_dir)
    print(f"Report: {(args.output_dir / 'index.html').resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
