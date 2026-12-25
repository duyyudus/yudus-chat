"""The diagram tool: reading the model's boxes and lines, laying them out, and the SVG."""

import base64
import itertools
from typing import Any

import pytest

from yudus_chat import elk
from yudus_chat.tools import diagram, draw
from yudus_chat.tools.registry import ArgumentError, CallRunner, ToolContext


def boxes(laid: dict[str, Any], prefix: str) -> list[dict[str, Any]]:
    out = [laid] if laid["id"].startswith(prefix) and laid["id"] != "root" else []
    return out + [b for c in laid.get("children") or [] for b in boxes(c, prefix)]


def overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (
        a["x"] < b["x"] + b["width"]
        and b["x"] < a["x"] + a["width"]
        and a["y"] < b["y"] + b["height"]
        and b["y"] < a["y"] + a["height"]
    )


def test_many_boxes_do_not_overlap_and_lines_go_around_them() -> None:
    graph = diagram.read_graph(
        {
            "nodes": [
                {
                    "id": f"n{i}",
                    "label": f"Step {i} " + "with words " * (i % 4),
                    "group": f"G{i % 3}",
                }
                for i in range(40)
            ],
            "edges": [{"from": f"n{i}", "to": f"n{(i * 7 + 1) % 40}"} for i in range(40)],
        }
    )
    laid, _ = diagram.place(graph, "DOWN")
    nodes = boxes(laid, "n")
    assert len(nodes) == 40 and len(boxes(laid, "g")) == 3
    assert not any(overlap(a, b) for a, b in itertools.combinations(nodes, 2))
    lines = [s for e in laid["edges"] for s in e["sections"]]
    assert len(lines) >= 40
    for s in lines:
        points = [s["startPoint"], *s.get("bendPoints", []), s["endPoint"]]
        for p, q in itertools.pairwise(points):
            line = {
                "x": min(p["x"], q["x"]) + 0.5,
                "y": min(p["y"], q["y"]) + 0.5,
                "width": abs(p["x"] - q["x"]) - 1,
                "height": abs(p["y"] - q["y"]) - 1,
            }
            crossed = [
                n for n in nodes if max(line["width"], line["height"]) > 2 and overlap(line, n)
            ]
            assert not crossed


def test_reads_what_loose_models_give() -> None:
    graph = diagram.read_graph(
        {
            "nodes": '[{"id": "a", "text": "Start", "type": "Terminator"}, "b", {"id": "c"}]',
            "edges": [
                "a -> b: go",
                ["b", "c", "on"],
                {"source": "Start", "target": "C"},
                "a-->|x|c",
            ],
        }
    )
    assert [(n.label, n.shape) for n in graph.nodes] == [
        ("Start", "pill"),
        ("b", "box"),
        ("c", "box"),
    ]
    assert [(e.source, e.target, e.label) for e in graph.edges] == [
        ("n0", "n1", "go"),
        ("n1", "n2", "on"),
        ("n0", "n2", ""),
        ("n0", "n2", "x"),
    ]


@pytest.mark.parametrize(
    ("args", "said"),
    [
        ({"nodes": [], "edges": []}, "Give `nodes`"),
        ({"nodes": ["a"], "edges": [{"from": "a", "to": "zed"}]}, "zed"),
        ({"nodes": ["a", "a"], "edges": []}, "each needs its own"),
        ({"nodes": [{"id": "a", "group": "b"}, "b"], "edges": []}, "is a box"),
        (
            {
                "nodes": [{"id": "a", "group": "g"}],
                "groups": [{"id": "g", "parent": "h"}, {"id": "h", "parent": "g"}],
            },
            "inside itself",
        ),
        ({"nodes": [str(i) for i in range(300)], "edges": []}, "too much"),
    ],
)
def test_tells_the_model_what_is_wrong(args: dict[str, Any], said: str) -> None:
    with pytest.raises(ArgumentError, match=said):
        diagram.read_graph(args)


async def test_the_picture_is_a_safe_svg_with_every_text() -> None:
    ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
    runner = CallRunner([diagram.TOOL, draw.TOOL], ctx)
    shapes = [
        {"id": s, "label": f"{s} <b> & \x07co", "shape": s, "color": c}
        for s, c in zip(diagram.SHAPES, itertools.cycle(["red", "#123456", "nope"]), strict=False)
    ]
    edges = [
        {"from": "box", "to": s, "label": "both & all", "arrow": "both", "style": "dashed"}
        for s in diagram.SHAPES
    ]
    args = {
        "nodes": shapes,
        "edges": [*edges, {"from": "Empty", "to": "box"}],
        "groups": [{"id": "Empty"}],
        "title": "All shapes",
    }
    out = (await runner.run("c", "diagram", args)).result
    assert out.ok, out.text
    [image] = out.meta["images"]
    svg = base64.b64decode(image["data"]).decode()
    assert image["name"] == "all-shapes.svg" and image["number"] == 1
    for s in diagram.SHAPES:
        assert f"{s} &lt;b&gt; &amp; co" in svg
    assert svg.count("both &amp; all") == len(diagram.SHAPES) and ">Empty<" in svg
    assert out.model_images
    # Made again, it takes the first one's place; `edits` are for drawings only.
    again = (await runner.run("c", "diagram", {**args, "replaces": [1]})).result
    assert again.meta["replaces"] == [1]
    edit = {"picture": 2, "edits": [{"old_text": "a", "new_text": "b"}]}
    refused = (await runner.run("c", "draw", edit)).result
    assert not refused.ok and "no drawing" in refused.text


def test_text_is_broken_to_fit() -> None:
    lines = diagram.wrap("Attach the receipts for everything\nabove 20 euro", 14, 120)
    assert len(lines) >= 3 and all(diagram.text_width(s, 14) <= 120 for s in lines)
    long = diagram.wrap("x" * 100 + " 日本語" * 20, 14, 120)
    assert all(diagram.text_width(s, 14) <= 120 for s in long)
    # Vietnamese letters are as wide as their base letters.
    assert diagram.text_width("Nguyễn Thị", 14) == diagram.text_width("Nguyen Thi", 14)


def test_elk_says_what_is_wrong_and_takes_long_graphs() -> None:
    with pytest.raises(elk.LayoutError, match="does not exist"):
        elk.layout([{"id": "r", "edges": [{"id": "e", "sources": ["x"], "targets": ["y"]}]}])
    # Deep recursion inside ELK must not overflow the thread's stack.
    nodes = [str(i) for i in range(diagram.MAX_NODES)]
    edges = [[a, b] for a, b in itertools.pairwise(nodes)]
    laid, _ = diagram.place(diagram.read_graph({"nodes": nodes, "edges": edges}), "DOWN")
    assert laid["height"] > laid["width"]


def test_it_starts_where_the_model_does() -> None:
    """Also if the process goes back, and if some boxes are in groups and others aren't."""
    graph = diagram.read_graph(
        {
            "nodes": [
                {"id": "start", "group": "A"},
                {"id": "check", "group": "B"},
                "route",
                {"id": "do", "group": "B"},
                {"id": "end", "group": "A"},
            ],
            "edges": ["start->check", "check->route", "check->start", "route->do", "do->end"],
        }
    )
    laid, _ = diagram.place(graph, "DOWN")
    top = {b["id"]: b["y"] for b in boxes(laid, "n")}
    assert min(top, key=lambda k: top[k]) == "n0"


def test_an_unreadable_direction_is_not_kept() -> None:
    edges = [["boss", f"person {i}"] for i in range(20)]
    nodes = ["boss", *(e[1] for e in edges)]
    wide, _ = diagram.place(diagram.read_graph({"nodes": nodes, "edges": edges}), "DOWN")
    assert wide["width"] < wide["height"]
    few, _ = diagram.place(diagram.read_graph({"nodes": nodes[:4], "edges": edges[:3]}), "DOWN")
    assert few["width"] > few["height"]


@pytest.mark.parametrize("edges", [["a->b", "b->c"], []])
@pytest.mark.parametrize("direction", ["DOWN", "RIGHT"])
def test_a_group_is_as_wide_as_its_name(direction: str, edges: list[str]) -> None:
    long = "A group with a name that is a good deal wider than what is in it"
    graph = diagram.read_graph(
        {
            "nodes": [{"id": "a", "group": "in"}, {"id": "b", "group": "in"}, "c"],
            "groups": [{"id": "out", "label": long + ", and more"}, {"id": "in", "parent": "out"}],
            "edges": edges,
        }
    )
    graph.groups[1].label = long
    [laid] = elk.layout([diagram._elk_graph(graph, direction)])
    for box in boxes(laid, "g"):
        name = next(g.label for g in graph.groups if g.key == box["id"])
        assert box["width"] >= diagram.text_width(name, diagram.SIZE, bold=True) + 28
        assert box["height"] < 400


@pytest.mark.parametrize(
    ("text", "ends", "label", "arrow", "dashed"),
    [
        ("step-1 -> step-2", "step-1 step-2", "", "end", False),
        ("api-gw->auth-svc: JWT", "api-gw auth-svc", "JWT", "end", False),
        ("a-b <-> c-d", "a-b c-d", "", "both", False),
        ("a-b <- c-d", "c-d a-b", "", "end", False),
        ("a-1 -.-> b-1", "a-1 b-1", "", "end", True),
        ("a-1 --- b-1", "a-1 b-1", "", "none", False),
        ("a-1 -.- b-1", "a-1 b-1", "", "none", True),
        ("a-1 - b-1", "a-1 b-1", "", "none", False),
        ("a-1 ==>|yes| b-1", "a-1 b-1", "yes", "end", False),
        ("a → b", "a b", "", "end", False),
    ],
)
def test_arrows_as_text(text: str, ends: str, label: str, arrow: str, dashed: bool) -> None:
    a, b = ends.split()
    [edge] = diagram.read_graph({"nodes": [a, b], "edges": [text]}).edges
    names = {"n0": a, "n1": b}
    assert (names[edge.source], names[edge.target]) == (a, b)
    assert (edge.label, edge.arrow, edge.dashed) == (label, arrow, dashed)


def test_a_circle_is_not_an_org_chart() -> None:
    def tree(*edges: str) -> bool:
        return diagram._is_tree(diagram.read_graph({"nodes": list("abcd"), "edges": list(edges)}))

    assert tree("a->b", "a->c", "c->d")
    assert not tree("a->b", "b->c", "c->a")
    assert not tree("a->a") and not tree("a->c", "b->c")


def test_lines_end_on_the_wave_of_a_document() -> None:
    node = diagram.Node("n0", "x", shape="document")
    box = {"x": 0, "y": 0, "width": 200, "height": 60}
    ends = [diagram._touch(node, box, (x, 60))[1] for x in (0, 50, 100, 150, 200)]
    assert ends == pytest.approx([54, 59, 54, 49, 54])


async def test_the_model_hears_that_the_direction_was_changed() -> None:
    runner = CallRunner([diagram.TOOL], ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    nodes = [f"step {i}" for i in range(25)]
    edges = [list(p) for p in itertools.pairwise(nodes)]
    args = {"nodes": nodes, "edges": edges, "direction": "right"}
    out = (await runner.run("c", "diagram", args)).result
    assert "It runs down, not right" in out.text and "keep_direction" in out.text
    kept = (await runner.run("c", "diagram", {**args, "keep_direction": True})).result
    assert kept.meta["width"] > 10 * kept.meta["height"] and "It runs" not in kept.text
    few = {"nodes": nodes[:3], "edges": edges[:2], "direction": "right"}
    assert "It runs" not in (await runner.run("c", "diagram", few)).result.text


async def test_a_diagram_may_be_longer_than_a_drawing() -> None:
    runner = CallRunner([diagram.TOOL], ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    nodes = [{"id": str(i), "label": "word " * 80, "detail": "more " * 80} for i in range(110)]
    out = (await runner.run("c", "diagram", {"nodes": nodes, "edges": []})).result
    assert out.ok, out.text
    assert len(base64.b64decode(out.meta["images"][0]["data"])) > draw.MAX_SOURCE


def test_a_layout_that_takes_too_long_is_said_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(elk, "SECONDS", 1)
    nodes = [str(i) for i in range(200)]
    edges = [[str(i), str((i * 37 + j) % 200)] for i in range(200) for j in (5, 9)]
    graph = diagram.read_graph({"nodes": nodes, "edges": edges})
    with pytest.raises(elk.LayoutError, match="more than 1 seconds"):
        elk.layout([diagram._elk_graph(graph, "DOWN")] * 3)


@pytest.mark.parametrize("direction", ["", "DOWN", "RIGHT"])
def test_boxes_without_lines_are_in_a_grid(direction: str) -> None:
    def shape(args: dict[str, Any]) -> float:
        laid, _ = diagram.place(diagram.read_graph(args), direction, keep=True)
        found = boxes(laid, "n")
        assert not any(overlap(a, b) for a, b in itertools.combinations(found, 2))
        return laid["width"] / laid["height"]

    many = shape({"nodes": [f"Item {i}" for i in range(60)]})
    assert 0.4 < many < 2.5
    # In groups, and the groups themselves, one of them with a line inside.
    nodes = [{"id": f"{g}{i}", "group": f"Group {g}"} for g in "abcdefgh" for i in range(6)]
    grouped = shape({"nodes": nodes, "edges": ["a0->a1"]})
    assert 0.3 < grouped < 3
    # Beside others that are connected.
    beside = shape({"nodes": [str(i) for i in range(30)], "edges": ["0->1", "1->2"]})
    assert 0.3 < beside < 3


def test_a_grid_reads_in_the_order_given() -> None:
    names = {"IT": ["Support", "Platform", "Apps", "Data", "Security"], "HR": ["Recruiting", "Pay"]}
    nodes = [{"id": n, "group": g} for g, ns in names.items() for n in ns]
    graph = diagram.read_graph({"nodes": nodes})
    laid, _ = diagram.place(graph, "DOWN")
    middle = {b["id"]: (round(b["y"] + b["height"] / 2), b["x"]) for b in boxes(laid, "n")}
    for group in graph.groups:
        inside = [n.key for n in graph.nodes if n.parent is group]
        assert sorted(inside, key=lambda key: middle[key]) == inside


def test_the_grid_leaves_connected_boxes_alone() -> None:
    def rows(*edges: str, groups: bool = False) -> list[tuple[str, str]]:
        nodes = [{"id": c, **({"group": c + "!"} if groups else {})} for c in "abcde"]
        graph = diagram.read_graph({"nodes": nodes, "edges": list(edges)})
        return diagram._rows(graph, "DOWN")

    assert rows("a->b", "a->c", "c->d", "d->e") == []
    assert rows("a->b") == []  # three are left: one row
    assert rows() == [("n0", "n2"), ("n1", "n3"), ("n2", "n4")]
    assert rows("a->b", "b->c", "c->d", "d->e", groups=True) == []
