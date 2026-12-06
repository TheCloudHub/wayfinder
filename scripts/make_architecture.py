"""Generate docs/architecture.html: a self-contained diagram in the style of
AWS reference architectures (bare service icons with labels, AWS Cloud and
Region groups, orthogonal connectors, numbered steps and a "How it works"
panel). Icons are inlined, so the page needs no network.

Icon sources (fetched into a throwaway folder, never committed):
  * AWS Architecture Icons, via the ``aws-icons`` npm package (MIT)
  * brand logos from ``simple-icons`` (CC0)

Rebuild the HTML and the README image:

    tmp=$(mktemp -d)
    (cd "$tmp" && npm init -y >/dev/null &&
     npm install --ignore-scripts aws-icons@3.3.0 simple-icons@16.39.0)
    # Amazon Ergo has no architecture icon; use the logo from its Bedrock
    # model card (the script trims it; needs Pillow).
    mkdir -p "$tmp/node_modules/aws-docs" && curl -so "$tmp/node_modules/aws-docs/amazon-ergo.png" \
      https://docs.aws.amazon.com/images/bedrock/latest/userguide/images/models/nova2pro.png
    python scripts/make_architecture.py "$tmp/node_modules" docs/architecture.html

    # 2x screenshot with any Chromium-based browser, then crop to content
    "<chrome or brave binary>" --headless=new --hide-scrollbars \
      --force-device-scale-factor=2 --window-size=1600,1045 \
      --screenshot=/tmp/arch.png "file://$PWD/docs/architecture.html"
    python - <<'PY'   # needs Pillow
    from PIL import Image, ImageChops, ImageOps
    im = Image.open("/tmp/arch.png").convert("RGB")
    box = ImageChops.difference(im, Image.new("RGB", im.size, "white")).point(lambda v: 255 if v > 8 else 0).getbbox()
    out = ImageOps.expand(im.crop(box), border=48, fill="white")
    out.quantize(colors=256, dither=Image.Dither.NONE).save("docs/architecture.png", optimize=True)
    PY

Animated walkthrough (README GIF): one frame per "How it works" step, the
step's path highlighted and the rest dimmed. Needs Pillow and a Chromium-based
browser:

    python scripts/make_architecture.py "$tmp/node_modules" docs/architecture.html \
      --gif docs/architecture.gif --browser "<chrome or brave binary>"

Every SVG is checked for scripts, event handlers and external references
before it is inlined.

usage: python scripts/make_architecture.py <icons node_modules dir> <output html>
       [--gif <output gif> --browser <chromium binary>]
"""
import argparse
import base64
import io
import re
import subprocess
import tempfile
from pathlib import Path

_ap = argparse.ArgumentParser(description="Generate the Wayfinder architecture diagram.")
_ap.add_argument("icons", type=Path, help="node_modules dir with aws-icons and simple-icons")
_ap.add_argument("out", type=Path, help="output HTML")
_ap.add_argument("--gif", type=Path, help="also write an animated step-by-step GIF")
_ap.add_argument("--browser", help="Chromium-based browser binary for --gif screenshots")
ARGS = _ap.parse_args()
NM = ARGS.icons
OUT = ARGS.out
AWS = NM / "aws-icons" / "icons"
SI = NM / "simple-icons" / "icons"
BAD = re.compile(r"<script|javascript:|\bon[a-z]+\s*=|<foreignObject|href\s*=\s*\"http", re.I)

W, H = 1600, 1045
S = 56  # standard icon size


def svg(path: Path, size: int, fill: str | None = None) -> str:
    s = path.read_text(encoding="utf-8")
    if BAD.search(s):
        raise SystemExit(f"refusing suspicious svg {path}")
    s = re.sub(r"<\?xml[^>]*>", "", s)
    s = re.sub(r"<title>.*?</title>", "", s, flags=re.S)
    attrs = f'width="{size}" height="{size}" aria-hidden="true" focusable="false"'
    if fill:
        attrs += f' fill="{fill}"'
    return s.replace("<svg ", f"<svg {attrs} ", 1)


def aws(kind, name, size=S):
    return svg(AWS / kind / f"{name}.svg", size)


def brand_tile(slug, color, size=S):
    """Brand logo on a light rounded tile, sized like an AWS service icon."""
    inner = svg(SI / f"{slug}.svg", int(size * 0.6), f"#{color}")
    return f'<div class="tile" style="width:{size}px;height:{size}px">{inner}</div>'


def docs_tile(name, size=S):
    """PNG logo from the AWS docs, trimmed to its content, on a light tile."""
    from PIL import Image, ImageChops  # dev-only dependency

    im = Image.open(NM / "aws-docs" / f"{name}.png").convert("RGBA")
    # The docs image sits on white: make near-white transparent, then crop.
    r, g, b, a = im.split()
    ink = ImageChops.darker(ImageChops.darker(r, g), b).point(lambda v: 0 if v > 245 else 255)
    im.putalpha(ImageChops.multiply(a, ink))
    im = im.crop(im.getchannel("A").getbbox())
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    inner = f'<img src="{uri}" alt="" style="max-width:{int(size * 0.6)}px;max-height:{int(size * 0.6)}px">'
    return f'<div class="tile" style="width:{size}px;height:{size}px">{inner}</div>'


def brand(slug, color, size=16):
    return svg(SI / f"{slug}.svg", size, f"#{color}")


# ── Nodes: id -> (x, y, icon html, label html, size) ─────────────────────────
N = {}


def node(id_, x, y, icon, label, size=S):
    N[id_] = (x, y, icon, label, size)


# Which "How it works" steps each node takes part in (for the GIF).
NODE_STEPS = {
    "dev": {1}, "lambda": {1, 2, 3, 4, 5, 6, 7, 8}, "titan": {2, 6}, "nova": {4}, "s3v": {3, 6},
    "kb": {5}, "web": {5}, "mcp": {5}, "role": {10}, "ssm": {7}, "cw": {8},
    "ecr": {9}, "deployrole": {10, 11}, "state": {10}, "trail": {10},
    "gh": {9}, "gha": {9, 10, 11}, "tf": {10}, "ergo": {11},
}


node("dev", 102, 150, aws("resource", "User"), "Developer<br><span>browser or API client</span>")
node("kb", 102, 335, aws("resource", "Documents"), "Seed knowledge base<br><span>data/knowledge_base</span>")
node("web", 102, 475, aws("resource", "Internet"), "Web documentation<br><span>public HTTPS URLs</span>")
node("mcp", 102, 615, brand_tile("modelcontextprotocol", "111111"), "MCP servers<br><span>resources, read-only tools</span>")

node("lambda", 412, 330, aws("architecture-service", "AWSLambda", 72),
     "AWS Lambda<br><span>wayfinder-api &middot; live</span>", 72)
node("titan", 684, 258, aws("architecture-service", "AmazonBedrock"), "Titan Text<br><span>Embeddings v2</span>")
node("nova", 834, 258, aws("architecture-service", "AmazonNova"), "Amazon Nova<br><span>2 Lite &middot; Converse</span>")
node("ergo", 984, 258, docs_tile("amazon-ergo"), "Amazon Ergo<br><span>LLM judge &middot; eval</span>")
node("s3v", 900, 398, aws("resource", "AmazonSimpleStorageServiceS3Vectors"),
     "Amazon S3 Vectors<br><span>knowledge-base index</span>")
node("role", 362, 512, aws("resource", "AWSIdentityAccessManagementRole"), "IAM role<br><span>execution &middot; boundary</span>")
node("ssm", 580, 512, aws("resource", "AWSSystemsManagerParameterStore"),
     "Parameter Store<br><span>/wayfinder/mcp/*</span>")
node("cw", 740, 512, aws("resource", "AmazonCloudWatchLogs"), "CloudWatch Logs<br><span>full error detail</span>")

node("ecr", 420, 690, aws("architecture-service", "AmazonElasticContainerRegistry"),
     "Amazon ECR<br><span>Lambda image</span>")
node("deployrole", 620, 690, aws("architecture-service", "AWSIdentityandAccessManagement"),
     "IAM roles<br><span>deploy &middot; plan &middot; eval</span>")
node("state", 820, 690, aws("architecture-service", "AmazonSimpleStorageService"),
     "Amazon S3<br><span>Terraform state</span>")
node("trail", 990, 690, aws("architecture-service", "AWSCloudTrail"),
     "AWS CloudTrail<br><span>state audit &middot; alert</span>")

node("gh", 80, 880, brand_tile("github", "181717"), "GitHub<br><span>repository</span>")
node("gha", 260, 880, brand_tile("githubactions", "2088FF"), "GitHub Actions<br><span>CI &middot; Deploy &middot; Drift &middot; Eval</span>")
node("tf", 620, 880, brand_tile("terraform", "844FBA"), "Terraform<br><span>reviewed &middot; no-destroy</span>")


def c(id_):
    x, y, _, _, s = N[id_]
    return x + s / 2, y + s / 2


def side(id_, where, off=0):
    x, y, _, _, s = N[id_]
    return {
        "l": (x, y + s / 2 + off), "r": (x + s, y + s / 2 + off),
        "t": (x + s / 2 + off, y), "b": (x + s / 2 + off, y + s + 36),  # below the label
    }[where]


# ── Groups ───────────────────────────────────────────────────────────────────
groups = [
    # x, y, w, h, class, label, icon
    (300, 108, 800, 742, "g-cloud", "AWS Cloud", aws("architecture-group", "AWSCloudlogo", 32)),
    (322, 208, 756, 424, "g-region", "Region &middot; us-east-1", aws("architecture-group", "Region", 32)),
    (650, 228, 420, 138, "g-generic", "Amazon Bedrock", ""),
    (40, 300, 200, 460, "g-generic", "External sources", ""),
    (40, 860, 720, 150, "g-generic", "GitHub", ""),
]

# ── Connectors: points, dashed?, label, label xy ─────────────────────────────
lx, ly = side("lambda", "l"), side("lambda", "r")
LB = (448, 470)  # below Lambda's label + tech stack
E = [
    # 1 request: runs above the Region group, enters Lambda from the top
    ([side("dev", "r"), (480, 178), (480, 330)], False, "Function URL (AWS_IAM)", (392, 163), True),
    # 2/4 Bedrock
    ([side("lambda", "r", -20), (600, 346), (600, 297), (650, 297)], False, None, None, True),
    # 3/6 S3 Vectors
    ([side("lambda", "r", 14), (928, 380), side("s3v", "t")], False, None, None, True),
    # 5 ingestion bus (feeders have no arrowheads; one arrow into Lambda)
    ([side("kb", "r"), (270, 363)], True, None, None, False),
    ([side("web", "r"), (270, 503)], True, None, None, False),
    ([side("mcp", "r"), (270, 643), (270, 352), (412, 352)], True, None, None, True),
    # 7 Parameter Store, 8 logs: shared trunk from below Lambda's label
    ([LB, (448, 490), (608, 490), side("ssm", "t")], False, None, None, True),
    ([(608, 490), (768, 490), side("cw", "t")], False, None, None, True),
    # execution role assumed by Lambda
    ([(376, 512), (376, 396), (412, 396)], True, "assumes", (376, 478), True),
    # 9 push image; image deployed into the Region
    ([side("gha", "t"), (288, 718), side("ecr", "l")], False, "docker push", (354, 704), True),
    ([side("ecr", "t"), (448, 633)], False, "image", (480, 660), True),
    # 10 deploy
    ([side("gha", "r"), side("tf", "l")], False, "runs", (450, 896), True),
    ([side("tf", "t"), (648, 788)], False, "OIDC", (648, 832), True),
    ([side("deployrole", "t"), (648, 633)], False, "apply", (606, 662), True),
    ([side("deployrole", "r"), side("state", "l")], True, "state", (762, 704), True),
    ([side("state", "r"), side("trail", "l")], True, "audit", (933, 704), True),
    # GitHub -> Actions
    ([side("gh", "r"), side("gha", "l")], False, None, None, True),
    # 11 eval: the Bedrock-only eval role calls the judge
    ([side("deployrole", "t", 18), (666, 650), (1088, 650), (1088, 282), side("ergo", "r")],
     True, "eval role &rarr; judge", (930, 664), True),
]

# Steps each connector belongs to, in the order of E above.
EDGE_STEPS = [
    {1}, {2, 4, 6}, {3, 6}, {5}, {5}, {5}, {7, 8}, {8}, {10},
    {9}, {9}, {10}, {10}, {10}, {10}, {10}, {9}, {11},
]
assert len(EDGE_STEPS) == len(E)

# Step badges: number -> (x, y)
B = {
    1: (250, 178), 2: (600, 322), 3: (720, 380), 4: (632, 297), 5: (270, 435),
    6: (840, 380), 7: (530, 490), 8: (700, 490), 9: (288, 770), 10: (648, 662), 11: (1088, 470),
}

STEPS = [
    ("Ask", "The developer sends a <b>SigV4-signed</b> HTTPS request to the Lambda <b>Function URL</b> (auth <code>AWS_IAM</code>; unsigned calls get 403)."),
    ("Embed", "Lambda (FastAPI on a container image) embeds the question with <b>Amazon Titan Text Embeddings v2</b> in Amazon Bedrock."),
    ("Retrieve", "It queries the <b>Amazon S3 Vectors</b> index for the top-k most similar chunks."),
    ("Answer", "Retrieved chunks are fenced as untrusted <code>&lt;document&gt;</code> blocks and sent to <b>Amazon Nova 2 Lite</b> (Converse API), which answers only from that context and cites sources."),
    ("Ingest", "Ingestion reads the seed knowledge base, <b>web pages</b> and <b>MCP servers</b> (resources and read-only tools). Outbound calls are HTTPS and pinned to public IPs (SSRF guard), with size, count and time caps."),
    ("Index", "Text is chunked (LangChain splitters), embedded and upserted with stable IDs. Re-ingesting a source purges its stale chunks."),
    ("Secrets", "MCP tokens are <code>${ssm:&hellip;}</code> references, read from <b>Parameter Store</b> SecureStrings under <code>/wayfinder/mcp/*</code> only, at connect time."),
    ("Observe", "Full error detail goes to <b>CloudWatch Logs</b>. Callers get specific error codes without internals."),
    ("Build", "Changes reach <code>main</code> only by pull request. <b>GitHub Actions</b> runs CI (tests, SAST, dependency and secret scans, <code>terraform test</code>, TFLint, Checkov), then pushes a linux/amd64 image to <b>Amazon ECR</b>."),
    ("Deploy", "After reviewer approval, <b>Terraform</b> assumes the deploy role via <b>GitHub OIDC</b> and applies with a no-destroy guard. The execution role is capped by a permissions boundary. State in S3 is audited by <b>CloudTrail</b>; a weekly drift check uses a read-only role."),
    ("Evaluate", "The <b>Eval</b> workflow runs only for allowlisted users and after reviewer approval. With the Bedrock-only eval role it regenerates answers, and <b>Amazon Ergo</b> judges groundedness, relevance and abstention (median of 3) against quality gates."),
]


def path_d(pts):
    return "M" + " L".join(f"{x:.0f},{y:.0f}" for x, y in pts)


CSS = f"""
*{{box-sizing:border-box}}
html,body{{margin:0;background:#fff}}
body{{font-family:"Amazon Ember",Arial,Helvetica,sans-serif;color:#232f3e}}
#canvas{{position:relative;width:{W}px;height:{H}px;margin:0 auto;background:#fff}}
.title{{position:absolute;left:40px;top:28px}}
.title h1{{margin:0;font-size:24px;font-weight:700}}
.title p{{margin:5px 0 0;color:#545b64;font-size:13.5px}}
.group{{position:absolute}}
.glabel{{position:absolute;left:0;top:0;display:flex;align-items:center;gap:8px;font-size:13px;white-space:nowrap}}
.gi svg{{display:block}}
.g-cloud{{border:1px solid #232f3e}}
.g-region{{border:1px dashed #00a4a6}}
.g-region .glabel{{color:#00a4a6}}
.g-generic{{border:1px dashed #7d8998}}
.g-generic .glabel{{left:10px;top:8px;color:#545b64}}
.node{{position:absolute;width:160px;text-align:center}}
.node .icon{{display:flex;justify-content:center}}
.node .icon svg{{display:block}}
.tile{{display:flex;align-items:center;justify-content:center;border-radius:6px;background:#f2f3f3;border:1px solid #d5dbdb}}
.label{{margin-top:6px;font-size:12.5px;line-height:1.3;color:#232f3e}}
.label span{{color:#545b64;font-size:11.5px}}
.stack{{position:absolute;width:160px;display:flex;justify-content:center;gap:7px}}
.bt svg{{display:block}}
svg.edges{{position:absolute;left:0;top:0;pointer-events:none}}
.e{{fill:none;stroke:#545b64;stroke-width:1.5}}
.e.dash{{stroke-dasharray:5 4}}
.elabel{{position:absolute;transform:translate(-50%,-50%);background:#fff;font-size:11px;color:#545b64;padding:0 4px;white-space:nowrap}}
.badge{{position:absolute;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;background:#232f3e;color:#fff;
  font-size:12px;font-weight:700;display:flex;align-items:center;justify-content:center}}
.badge.s{{position:static;margin:0;flex:0 0 22px}}
.steps{{position:absolute;left:1140px;top:108px;width:420px}}
.steps h2{{margin:0 0 12px;font-size:15px}}
.steps ol{{list-style:none;margin:0;padding:0}}
.steps li{{display:flex;gap:10px;margin:0 0 12px;font-size:12.5px;line-height:1.45;color:#414750}}
.steps .sh{{color:#232f3e}}
code{{font-family:Menlo,Consolas,monospace;font-size:11px;background:#f2f3f3;padding:0 3px;border-radius:3px}}
.foot{{position:absolute;left:40px;bottom:8px;font-size:10px;color:#879196}}
.dim{{opacity:.16}}
path.e.dim{{opacity:.12}}
path.e.hl{{stroke:#ff9900;stroke-width:3}}
.elabel.hl{{color:#c45500;font-weight:700}}
.badge.hl{{background:#ff9900;transform:scale(1.35)}}
.node.hl .label{{font-weight:700}}
.steps li.dim{{opacity:.28}}
.steps li.hl{{background:#fff4e5;border-radius:6px;box-shadow:0 0 0 6px #fff4e5}}
.steps li.hl .badge.s{{background:#ff9900}}
"""

def state(steps, step):
    """'' (normal), ' hl' (part of the highlighted step) or ' dim'."""
    if step is None:
        return ""
    return " hl" if step in steps else " dim"


def render(step=None):
    """The page; with `step`, that step's path is highlighted and the rest dimmed."""
    edges, labels = [], []
    for (pts, dashed, label, xy, head), steps in zip(E, EDGE_STEPS, strict=True):
        st = state(steps, step)
        cls = ("e dash" if dashed else "e") + st
        arrow = "arrowhl" if st == " hl" else "arrow"
        marker = f' marker-end="url(#{arrow})"' if head else ""
        edges.append(f'<path class="{cls}" d="{path_d(pts)}"{marker}/>')
        if label:
            labels.append(f'<div class="elabel{st}" style="left:{xy[0]}px;top:{xy[1]}px">{label}</div>')

    nodes_html = []
    for id_, (x, y, icon, label, s) in N.items():
        nodes_html.append(
            f'<div class="node{state(NODE_STEPS[id_], step)}" id="{id_}" style="left:{x + s / 2 - 80:.0f}px;top:{y}px">'
            f'<div class="icon" style="height:{s}px">{icon}</div><div class="label">{label}</div></div>'
        )

    stack = "".join(
        f'<span class="bt">{brand(slug, col)}</span>'
        for slug, col in [("docker", "1D63ED"), ("python", "3776AB"), ("fastapi", "009688"),
                          ("langchain", "1C3C3C"), ("modelcontextprotocol", "111111")]
    )
    lx0, ly0, *_ = N["lambda"]
    stack_html = (f'<div class="stack{state(NODE_STEPS["lambda"], step)}" '
                  f'style="left:{lx0 + 36 - 80}px;top:{ly0 + 72 + 40}px">{stack}</div>')

    groups_html = "".join(
        f'<div class="group {cls}" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px">'
        f'<div class="glabel">{f"<span class=gi>{ic}</span>" if ic else ""}<span>{lab}</span></div></div>'
        for x, y, w, h, cls, lab, ic in groups
    )
    badges = "".join(
        f'<div class="badge{state({n}, step)}" style="left:{x}px;top:{y}px">{n}</div>' for n, (x, y) in B.items()
    )

    def li_attr(i):
        return f' class="{state({i}, step).strip()}"' if step else ""

    steps_html = "".join(
        f'<li{li_attr(i)}><span class="badge s">{i}</span><div><b class="sh">{h}</b> {t}</div></li>'
        for i, (h, t) in enumerate(STEPS, 1)
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width={W}">
<title>Wayfinder: architecture</title>
<style>{CSS}</style>
</head>
<body>
<div id="canvas">
  <div class="title"><h1>Wayfinder: Developer Onboarding RAG on AWS</h1>
  <p>Serverless retrieval-augmented generation with AWS Lambda, Amazon Bedrock and Amazon S3 Vectors, plus web and MCP ingestion</p></div>
  {groups_html}
  <svg class="edges" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
    <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse">
    <path d="M0,0 L10,5 L0,10 z" fill="#545b64"/></marker>
    <marker id="arrowhl" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
    <path d="M0,0 L10,5 L0,10 z" fill="#ff9900"/></marker></defs>
    {''.join(edges)}
  </svg>
  {''.join(nodes_html)}
  {stack_html}
  {''.join(labels)}
  {badges}
  <div class="steps"><h2>How it works</h2><ol>{steps_html}</ol></div>
  <div class="foot">Icons: AWS Architecture Icons (via aws-icons, MIT), Amazon Ergo logo from its Bedrock model card &middot; brand logos from Simple Icons (CC0). Trademarks belong to their owners.</div>
</div>
</body>
</html>
"""
OUT.parent.mkdir(parents=True, exist_ok=True)
page = render()
OUT.write_text(page, encoding="utf-8")
print(f"wrote {OUT} ({len(page) // 1024} KiB)")


def make_gif(gif: Path, browser: str) -> None:
    """Screenshot the overview plus one frame per step and stitch a looping GIF."""
    from PIL import Image, ImageChops  # dev-only dependency

    frames, durations = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for step in [None, *range(1, len(STEPS) + 1)]:
            html = Path(tmp) / f"f{step or 0}.html"
            png = Path(tmp) / f"f{step or 0}.png"
            html.write_text(render(step), encoding="utf-8")
            subprocess.run(  # noqa: S603 - fixed argv, local files only
                [browser, "--headless=new", "--hide-scrollbars", "--force-device-scale-factor=1",
                 f"--window-size={W},{H}", f"--screenshot={png}", html.as_uri()],
                check=True, capture_output=True, timeout=120,
            )
            frames.append(Image.open(png).convert("RGB"))
            durations.append(3000 if step is None else 2200)
    # One crop box for every frame: the overview's content plus a margin.
    full = frames[0]
    bg = Image.new("RGB", full.size, "white")
    box = ImageChops.difference(full, bg).point(lambda v: 255 if v > 8 else 0).getbbox()
    pad = 24
    box = (max(box[0] - pad, 0), max(box[1] - pad, 0), min(box[2] + pad, W), min(box[3] + pad, H))
    out = [f.crop(box).quantize(colors=96, dither=Image.Dither.NONE) for f in frames]
    out[0].save(gif, save_all=True, append_images=out[1:], duration=durations, loop=0, optimize=True)
    print(f"wrote {gif} ({gif.stat().st_size // 1024} KiB, {len(out)} frames)")


if ARGS.gif:
    if not ARGS.browser:
        raise SystemExit("--gif needs --browser <chromium binary>")
    make_gif(ARGS.gif, ARGS.browser)
