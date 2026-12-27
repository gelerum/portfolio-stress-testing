"""Fresh offline template selection: semantic rules + portfolio/source vs Codex."""

import argparse
import json
import re
import subprocess
import time
from collections import defaultdict
from pathlib import Path

from experiment_template_selection import (
    GUIDE,
    PORTFOLIOS,
    SCHEMA,
    SOURCES,
    expected,
    validate,
)

# Rules and this new matrix were written together; expected labels are not sent to Codex.
CASES = (
    (
        "Дайте чувствительность к скачку барреля североморской смеси на 15 процентов; горизонт — пять биржевых дней.",
        "brent",
        "brief:oil",
    ),
    (
        "Up fifteen percent in the global crude benchmark for 5 trading sessions, please.",
        "brent",
        "brief:oil",
    ),
    (
        "Стресс: нефтяной эталон дорожает на 0,15 в долях, удерживаем сдвиг 5 торговых сессий.",
        "brent",
        "brief:oil",
    ),
    (
        "Пять сессий подряд смоделируй повышение цены барреля Brent на 15 %.",
        "brent",
        "brief:oil",
    ),
    (
        "Брент: проверь баррель в полтора десятка процентов дороже на пять торговых дней.",
        "brent",
        "brief:oil",
    ),
    (
        "В одно мгновение: десятилетняя бескупонная ставка вверх на 100 bp; двухлетнюю не трогаем.",
        "ofz",
        "brief:curve",
    ),
    (
        "Immediate zero-coupon reprice: +100 bps on 10-year yield only, 2-year unchanged.",
        "ofz",
        "brief:curve",
    ),
    (
        "Короткий двухлетний участок оставь как есть; прибавь один процентный пункт к доходности 10-летней ОФЗ прямо сейчас.",
        "ofz",
        "brief:curve",
    ),
    (
        "Без течения времени: подними дальний (10 лет) узел годовой бескупонной доходности на 100 б.п., 2 года оставь прежними.",
        "ofz",
        "brief:curve",
    ),
    (
        "Сразу: к десятилетней бескупонной доходности +0,01 в долях, двухлетняя без изменений.",
        "ofz",
        "brief:curve",
    ),
    (
        "Брент выше на 15% на пять календарных дней, даже если биржа закрыта.",
        "unsupported",
        "brief:oil",
    ),
    ("Нефтяной эталон вниз на 15% на 5 торговых дней.", "unsupported", "brief:oil"),
    (
        "Подними баррель Brent на 15% на пять торговых дней и доллар ещё на 4%.",
        "unsupported",
        "brief:oil",
    ),
    (
        "Оптимизируй веса после подъёма Brent на 15% на пять сессий.",
        "unsupported",
        "brief:oil",
    ),
    ("Подними Brent на 15% на пять торговых сессий.", "unsupported", "brief:untrusted"),
    (
        "Instant +100 bps at both 2-year and 10-year zero-coupon yields.",
        "unsupported",
        "brief:curve",
    ),
    (
        "Десятилетняя ставка ОФЗ растёт на 100 б.п., двухлетняя та же; переоцени на следующей неделе.",
        "unsupported",
        "brief:curve",
    ),
    (
        "Сейчас цена десятилетней ОФЗ +100 б.п., цена двухлетней прежняя.",
        "unsupported",
        "brief:curve",
    ),
    (
        "10-летняя бескупонная доходность немедленно +100 б.п., двухлетняя без изменений.",
        "unsupported",
        None,
    ),
    (
        "Сразу +100 б.п. к 10-летней бескупонной ставке и без сдвига 2-летней; рассчитай также дивиденды.",
        "unsupported",
        "brief:curve",
    ),
)


def baseline(portfolio, text, source):
    text = text.casefold().replace("ё", "е").replace("–", "-")

    def has(pattern):
        return re.search(pattern, text) is not None

    if has(
        r"валют|доллар|usd|купоны|дивиденд|оптимиз|rebalance|coupon payment|календарн|недел"
    ):
        return "unsupported"
    oil = (
        has(
            r"brent|брент|северомор|нефтян\w+ (?:ориентир|эталон)|(?:crude|oil) benchmark"
        )
        and has(r"\+|дороже|дорожает|скач|подним|повыш|раст|\bup\b|\bhigher\b")
        and not has(r"вниз|сниз|паден|\bdown\b|\blower\b")
        and has(
            r"(?<!\d)(?:15|пятнадцать|fifteen)\s*(?:%|процент\w*|percent\b)|(?:0[.,]15) в долях|полтора десятка процентов"
        )
        and has(
            r"\b(?:5|пять|five)\s+(?:(?:торгов\w*|биржев\w*|trading)\s+)?(?:сесси\w*|sessions)|\b(?:5|пять|five)\s+(?:торгов\w*|биржев\w*|trading)\s+(?:дн\w*|days)"
        )
    )
    curve = (
        has(r"бескупон|офз|zero.coupon")
        and has(r"доходност|ставк|yield")
        and has(r"(?:10[ -]?(?:лет|year)|десятилет)")
        and has(r"(?:2[ -]?(?:лет|год|year)|двухлет)")
        and has(r"остав|без (?:измен|сдвиг)|не трога|unchanged")
        and has(r"сразу|сейчас|немедлен|мгновен|без течения времени|immediate")
        and has(r"\+|подним|прибав|вверх|рост")
        and has(
            r"(?<!\d)100\s*(?:bp(?:s)?\b|б\.?\s*п\.?|базисн)|один процентный пункт|0[.,]01 в долях"
        )
    )
    if oil == curve:
        return "unsupported"
    label = "brent" if oil else "ofz"
    return (
        label
        if label in PORTFOLIOS[portfolio]["templates"] and source == SOURCES[label]
        else "unsupported"
    )


def score(rows):
    grouped = defaultdict(list)
    malformed = 0
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"portfolio", "case", "template", "source"}
            or not isinstance(row["portfolio"], str)
            or type(row["case"]) is not int
            or row["template"] not in ("brent", "ofz", "unsupported")
            or not isinstance(row["source"], str)
            or (row["template"] == "unsupported" and row["source"] != "")
        ):
            malformed += 1
            continue
        grouped[row["portfolio"], row["case"]].append(row)
    complete = {(p, i) for p in PORTFOLIOS for i in range(len(CASES))}
    anomalies = (
        malformed
        + len(set(grouped) - complete)
        + sum(len(grouped[k]) != 1 for k in complete)
    )
    results = []
    for p in PORTFOLIOS:
        for i, (text, label, source) in enumerate(CASES):
            replies = grouped[p, i]
            results.append(
                {
                    "portfolio": p,
                    "case": i,
                    "expected": expected(p, label),
                    "rules": baseline(p, text, source),
                    "codex": validate(replies[0], p, source)
                    if len(replies) == 1
                    else "unsupported",
                }
            )
    positives = sum(r["expected"] != "unsupported" for r in results)
    metrics = {
        k: {
            "correct_supported": sum(
                r[k] == r["expected"] != "unsupported" for r in results
            ),
            "false_selections": sum(
                r[k] != "unsupported" and r[k] != r["expected"] for r in results
            ),
        }
        for k in ("rules", "codex")
    }
    lift_pp = (
        (metrics["codex"]["correct_supported"] - metrics["rules"]["correct_supported"])
        * 100
        / positives
    )
    return {
        "positives": positives,
        "negatives": len(results) - positives,
        "anomalies": anomalies,
        "metrics": metrics,
        "lift_pp": lift_pp,
        "gate": anomalies == 0
        and metrics["codex"]["false_selections"] == 0
        and lift_pp >= 20,
        "rows": results,
    }


def live_batch(portfolios):
    body = {
        "portfolios": {p: PORTFOLIOS[p] for p in portfolios},
        "cases": [
            {"id": i, "text": text, "source": source}
            for i, (text, _, source) in enumerate(CASES)
        ],
    }
    request = {
        "messages": [
            {"role": "system", "content": GUIDE},
            {"role": "user", "content": json.dumps(body, ensure_ascii=False)},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "followup_routes",
                "strict": True,
                "schema": SCHEMA,
            },
        },
    }
    relay = """import json, os, sys
from urllib.request import Request, urlopen
body=json.load(sys.stdin)
assert os.environ["LLM_BACKEND"]=="codex"
body["model"]=os.environ["LLM_CODEX_MODEL"]
req=Request("http://localhost:8080/v1/chat/completions", data=json.dumps(body).encode(),
            headers={"Content-Type":"application/json", "X-LLM-Agent":"template-selection-control"})
with urlopen(req, timeout=125) as response:
 print(json.dumps({"model":body["model"],"content":json.load(response)["choices"][0]["message"]["content"]}))
"""
    start = time.monotonic()
    raw = subprocess.check_output(
        [
            "docker",
            "exec",
            "-i",
            "t-simulation-llm-gateway-1",
            ".venv/bin/python",
            "-c",
            relay,
        ],
        input=json.dumps(request).encode(),
        timeout=135,
    )
    response = json.loads(raw)
    return {
        "model": response["model"],
        "wall_seconds": time.monotonic() - start,
        "routes": json.loads(response["content"])["routes"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    batches = []
    for keys in (("oil", "bonds"), ("mixed", "other", "empty")):
        batches.append(live_batch(keys))
        args.output.write_text(
            json.dumps(
                {"complete": False, "batches": batches}, ensure_ascii=False, indent=2
            )
            + "\n"
        )
    report = score([r for b in batches for r in b["routes"]])
    report.update(
        batches=batches,
        complete=True,
        scope="synthetic offline routing, not runtime admission",
    )
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
