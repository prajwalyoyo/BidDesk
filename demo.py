import json, re, sys
from pathlib import Path

sys.path.insert(0, "layer/python")
from domain import validate, compare, negotiate, retrieve, render


def offline(data):
    data = validate(data)
    terms = sorted(set(re.findall("[a-z]{4,}", data["question"].lower())))

    def embed(t):
        return [t.lower().count(w) for w in terms]

    rows = compare(data)
    return dict(
        ranking=rows,
        proposal=negotiate(rows, data["quantity"]),
        sources=retrieve(data, embed),
        notes="Offline rehearsal using word overlap. No models called. Confirm terms with buyer.",
    )


if __name__ == "__main__":
    print(
        render(
            offline(
                json.loads(
                    Path(
                        sys.argv[1] if len(sys.argv) > 1 else "examples/request.json"
                    ).read_text()
                )
            )
        )
    )
