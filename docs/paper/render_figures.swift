import CoreGraphics
import CoreText
import Foundation

struct Assignment: Decodable {
    let operation: String
    let machine: String
    let start: Int
    let end: Int
    let frozen: Bool
}

struct Schedule: Decodable { let entries: [Assignment] }

struct Replay: Decodable {
    let label: String
    let active_schedule: Schedule
    let new_work_overlapping_true_outage: [String]?

    enum CodingKeys: String, CodingKey {
        case label = "case"
        case active_schedule, new_work_overlapping_true_outage
    }
}

struct Outage: Decodable { let machine: String; let start: Int; let end: Int }
struct Results: Decodable { let actual_event: Outage; let baseline: Schedule; let cases: [Replay] }

func color(_ hex: Int) -> CGColor {
    CGColor(red: CGFloat((hex >> 16) & 255) / 255, green: CGFloat((hex >> 8) & 255) / 255,
            blue: CGFloat(hex & 255) / 255, alpha: 1)
}

let ink = color(0x203347), muted = color(0x536674), blue = color(0x275479)
let teal = color(0x2C6469), paleBlue = color(0xEEF4F9), paleTeal = color(0xEAF4F3)
let gray = color(0x68747D), grid = color(0xD9E0E5), white = color(0xFFFFFF)
let red = color(0xA42828), paleRed = color(0xF9E8E8)

func label(_ ctx: CGContext, _ text: String, at point: CGPoint, size: CGFloat = 11,
           bold: Bool = false, center: Bool = false, paint: CGColor = ink) {
    let font = CTFontCreateWithName((bold ? "Helvetica-Bold" : "Helvetica") as CFString, size, nil)
    let attributes = [
        NSAttributedString.Key(kCTFontAttributeName as String): font,
        NSAttributedString.Key(kCTForegroundColorAttributeName as String): paint,
    ] as [NSAttributedString.Key: Any]
    let line = CTLineCreateWithAttributedString(NSAttributedString(string: text, attributes: attributes))
    let width = CGFloat(CTLineGetTypographicBounds(line, nil, nil, nil))
    ctx.textMatrix = .identity
    ctx.textPosition = CGPoint(x: point.x - (center ? width / 2 : 0), y: point.y)
    CTLineDraw(line, ctx)
}

func line(_ ctx: CGContext, _ a: CGPoint, _ b: CGPoint, paint: CGColor = muted, width: CGFloat = 0.8) {
    ctx.setStrokeColor(paint)
    ctx.setLineWidth(width)
    ctx.move(to: a)
    ctx.addLine(to: b)
    ctx.strokePath()
}

func arrow(_ ctx: CGContext, _ a: CGPoint, _ b: CGPoint) {
    line(ctx, a, b)
    let angle = atan2(b.y - a.y, b.x - a.x)
    let tail = CGPoint(x: b.x - 5 * cos(angle), y: b.y - 5 * sin(angle))
    ctx.setFillColor(muted)
    ctx.move(to: b)
    ctx.addLine(to: CGPoint(x: tail.x - 2.8 * sin(angle), y: tail.y + 2.8 * cos(angle)))
    ctx.addLine(to: CGPoint(x: tail.x + 2.8 * sin(angle), y: tail.y - 2.8 * cos(angle)))
    ctx.closePath()
    ctx.fillPath()
}

func box(_ ctx: CGContext, _ rect: CGRect, _ title: String, _ detail: String,
         fill: CGColor = paleBlue, stroke: CGColor = blue) {
    let shape = CGPath(roundedRect: rect, cornerWidth: 4, cornerHeight: 4, transform: nil)
    ctx.addPath(shape)
    ctx.setFillColor(fill)
    ctx.setStrokeColor(stroke)
    ctx.setLineWidth(0.85)
    ctx.drawPath(using: .fillStroke)
    label(ctx, title, at: CGPoint(x: rect.midX, y: rect.midY + 2), bold: true, center: true)
    label(ctx, detail, at: CGPoint(x: rect.midX, y: rect.midY - 12), size: 9, center: true, paint: muted)
}

func pdf(_ file: String, width: CGFloat, height: CGFloat, draw: (CGContext) -> Void) throws {
    var frame = CGRect(x: 0, y: 0, width: width, height: height)
    let url = URL(fileURLWithPath: file)
    guard let ctx = CGContext(url as CFURL, mediaBox: &frame, nil) else {
        throw CocoaError(.fileWriteUnknown)
    }
    ctx.beginPDFPage(nil)
    ctx.setFillColor(white)
    ctx.fill(frame)
    draw(ctx)
    ctx.endPDFPage()
    ctx.closePDF()
}

try pdf("docs/paper/figures/recovery-pipeline.pdf", width: 650, height: 216) { ctx in
    let lefts: [CGFloat] = [9, 169, 329, 489]
    let w: CGFloat = 150, h: CGFloat = 40, top: CGFloat = 122, bottom: CGFloat = 51
    let topLabels = [
        ("Operator report", "Free-text incident"),
        ("Translate and bind", "Schema and resource checks"),
        ("Accept and ingest", "Typed disruption event"),
        ("Investigate and compile", "Facts and bounded proposals"),
    ]
    let bottomLabels = [
        ("Verify stored entries", "Same invariant checker"),
        ("Commit new version", "Persist schedule and payload"),
        ("Check candidate", "Pre-commit invariants"),
        ("Solve with CP-SAT", "Recorded factory state"),
    ]
    for (i, x) in lefts.enumerated() {
        box(ctx, CGRect(x: x, y: top, width: w, height: h), topLabels[i].0, topLabels[i].1,
            fill: i <= 1 ? paleTeal : paleBlue, stroke: i <= 1 ? teal : blue)
        box(ctx, CGRect(x: x, y: bottom, width: w, height: h), bottomLabels[i].0, bottomLabels[i].1)
    }
    for i in 0..<3 {
        arrow(ctx, CGPoint(x: lefts[i] + w, y: top + h / 2), CGPoint(x: lefts[i + 1], y: top + h / 2))
        arrow(ctx, CGPoint(x: lefts[i + 1], y: bottom + h / 2), CGPoint(x: lefts[i] + w, y: bottom + h / 2))
    }
    let middle = lefts[2] + w / 2
    box(ctx, CGRect(x: lefts[2], y: 180, width: w, height: 33),
        "Structured event", "Translation bypassed", fill: paleTeal, stroke: teal)
    arrow(ctx, CGPoint(x: middle, y: 180), CGPoint(x: middle, y: top + h))
    let right = lefts[3] + w / 2
    arrow(ctx, CGPoint(x: right, y: top), CGPoint(x: right, y: bottom + h))
    let left = lefts[0] + w / 2
    arrow(ctx, CGPoint(x: left, y: bottom), CGPoint(x: left, y: 31))
    label(ctx, "Explain or roll back", at: CGPoint(x: left, y: 16), size: 10, bold: true, center: true)
}

let data = try Data(contentsOf: URL(fileURLWithPath: "docs/paper/machine_binding_results.json"))
let results = try JSONDecoder().decode(Results.self, from: data)
guard let correct = results.cases.first(where: { $0.label == "alias_correct" }),
      let substituted = results.cases.first(where: { $0.label == "alias_substitution" }) else {
    throw CocoaError(.fileReadCorruptFile)
}
let panels: [(String, Schedule, [String])] = [
    ("Baseline", results.baseline, []),
    ("Alias mapped to M1", correct.active_schedule, correct.new_work_overlapping_true_outage ?? []),
    ("Alias mapped to M2", substituted.active_schedule,
     substituted.new_work_overlapping_true_outage ?? []),
]
try pdf("docs/paper/figures/machine-binding-schedules.pdf", width: 370, height: 242) { ctx in
    let left: CGFloat = 42, unit: CGFloat = 14, lane: CGFloat = 15
    func x(_ minute: Int) -> CGFloat { left + CGFloat(minute) * unit }
    for (i, panel) in panels.enumerated() {
        let top = CGFloat(219 - i * 62)
        label(ctx, panel.0, at: CGPoint(x: left, y: top + 5), size: 11, bold: true)
        for (row, machine) in ["M1", "M2"].enumerated() {
            let y = top - lane * CGFloat(row + 1)
            label(ctx, machine, at: CGPoint(x: 14, y: y + 4), size: 9)
            let rect = CGRect(x: left, y: y, width: 22 * unit, height: lane)
            if machine == results.actual_event.machine {
                ctx.setFillColor(paleRed)
                ctx.fill(CGRect(x: x(results.actual_event.start), y: y,
                                width: x(results.actual_event.end) - x(results.actual_event.start),
                                height: lane))
            }
            ctx.setLineWidth(0.5)
            ctx.setStrokeColor(grid)
            ctx.stroke(rect)
            for item in panel.1.entries where item.machine == machine {
                let bar = CGRect(x: x(item.start), y: y + 2,
                                 width: CGFloat(item.end - item.start) * unit, height: lane - 4)
                let conflict = panel.2.contains(item.operation)
                ctx.setFillColor(conflict ? red : (item.frozen || i == 0 ? gray : blue))
                ctx.fill(bar)
                label(ctx, String(item.operation.dropLast(3)),
                      at: CGPoint(x: bar.midX, y: bar.minY + 2.5),
                      size: 8, bold: true, center: true, paint: white)
            }
        }
        ctx.saveGState()
        ctx.setLineDash(phase: 0, lengths: [2, 2])
        line(ctx, CGPoint(x: x(results.actual_event.start), y: top - 2 * lane),
             CGPoint(x: x(results.actual_event.start), y: top), paint: ink)
        ctx.restoreGState()
    }
    let ticks = [0, 4, 8, 12, 16, 20]
    for t in ticks {
        line(ctx, CGPoint(x: x(t), y: 65), CGPoint(x: x(t), y: 62))
        label(ctx, String(t), at: CGPoint(x: x(t), y: 51), size: 9, center: true)
    }
    label(ctx, "Schedule time (min)", at: CGPoint(x: 194, y: 36), size: 10, center: true)
    for (offset, swatch, caption) in [
        (0, paleRed, "Actual M1 outage"),
        (118, gray, "Baseline / frozen"),
        (233, red, "New outage conflict"),
    ] {
        let edge = CGFloat(offset) + 14
        ctx.setFillColor(swatch)
        ctx.fill(CGRect(x: edge, y: 13, width: 9, height: 8))
        label(ctx, caption, at: CGPoint(x: edge + 13, y: 12), size: 8.5)
    }
}

struct ArmSummary: Decodable {
    let reference_consistent: Int
    let inconsistent: Int
    let unresolved: Int
    let consistent_by_budget: [Int]
}

struct StudySummary: Decodable {
    let attempts_per_arm: Int
    let budgets_ms: [Int]
    let arms: [String: ArmSummary]
}

func renderStudy(_ summary: StudySummary) throws {
    let order = ["current", "clock", "evidence", "both", "rules", "reference"]
    let names = ["Free-text recovery", "Clock only", "Evidence only", "Evidence + clock",
                 "Deterministic evidence + clock", "Structured reference + clock"]
    let n = CGFloat(summary.attempts_per_arm)
    let unresolved = color(0xCBD3D9)

    try pdf("docs/paper/figures/study-outcomes.pdf", width: 620, height: 225) { ctx in
        let left: CGFloat = 173, width: CGFloat = 424
        for (index, policy) in order.enumerated() {
            let row = summary.arms[policy]!
            let y = CGFloat(177 - index * 26)
            label(ctx, names[index], at: CGPoint(x: 9, y: y + 4), size: 9.7)
            var x = left
            for (value, categoryColor, textColor) in [
                (row.reference_consistent, teal, white),
                (row.inconsistent, red, white),
                (row.unresolved, unresolved, ink),
            ] where value > 0 {
                let barWidth = CGFloat(value) / n * width
                ctx.setFillColor(categoryColor)
                ctx.fill(CGRect(x: x, y: y, width: barWidth, height: 17))
                if barWidth >= 16 {
                    label(ctx, String(value), at: CGPoint(x: x + barWidth / 2, y: y + 4),
                          size: 10, bold: true, center: true, paint: textColor)
                }
                x += barWidth
            }
        }
        label(ctx, "\(summary.attempts_per_arm) matched conditions per policy",
              at: CGPoint(x: 173, y: 205), size: 10.3, bold: true)
        let legend: [(CGFloat, CGColor, String)] = [
            (173, teal, "Reference-consistent commit"),
            (335, red, "Inconsistent commit"),
            (470, unresolved, "No new commit"),
        ]
        for (x, swatch, heading) in legend {
            ctx.setFillColor(swatch)
            ctx.fill(CGRect(x: x, y: 11, width: 10, height: 9))
            label(ctx, heading, at: CGPoint(x: x + 14, y: 10), size: 9)
        }
    }

    try pdf("docs/paper/figures/study-latency.pdf", width: 435, height: 245) { ctx in
        let left: CGFloat = 52, bottom: CGFloat = 66, width: CGFloat = 367, height: CGFloat = 135
        let low = log(Double(summary.budgets_ms.first!))
        let high = log(Double(summary.budgets_ms.last!))
        func x(_ ms: Int) -> CGFloat { left + width * CGFloat((log(Double(ms)) - low) / (high - low)) }
        for tick in stride(from: 0, through: 100, by: 25) {
            let y = bottom + height * CGFloat(tick) / 100
            line(ctx, CGPoint(x: left, y: y), CGPoint(x: left + width, y: y), paint: grid)
            label(ctx, "\(tick)", at: CGPoint(x: 29, y: y - 3), size: 9, center: true)
        }
        for budget in summary.budgets_ms {
            let point = x(budget)
            line(ctx, CGPoint(x: point, y: bottom), CGPoint(x: point, y: bottom - 4))
            label(ctx, String(budget), at: CGPoint(x: point, y: bottom - 15), size: 9, center: true)
        }
        label(ctx, "Provider-free processing budget (ms, log scale)",
              at: CGPoint(x: 233, y: 35), size: 10, center: true)
        label(ctx, "Reference-consistent commits (% of attempts)",
              at: CGPoint(x: left, y: 219), size: 10, bold: true)
        let series: [(String, CGColor, [CGFloat], String, CGFloat)] = [
            ("current", red, [2, 2], "Free-text recovery", 52),
            ("both", teal, [], "Evidence + clock", 146),
            ("reference", ink, [6, 3], "Structured reference", 291),
        ]
        for (policy, paint, dash, heading, legendX) in series {
            let row = summary.arms[policy]!
            let points = zip(summary.budgets_ms, row.consistent_by_budget).map {
                CGPoint(x: x($0), y: bottom + height * CGFloat($1) / n)
            }
            ctx.saveGState()
            ctx.setLineDash(phase: 0, lengths: dash)
            for (a, b) in zip(points, points.dropFirst()) {
                line(ctx, a, b, paint: paint, width: 1.7)
            }
            line(ctx, CGPoint(x: legendX, y: 17), CGPoint(x: legendX + 19, y: 17),
                 paint: paint, width: 1.7)
            ctx.restoreGState()
            ctx.setFillColor(paint)
            for point in points {
                ctx.fillEllipse(in: CGRect(x: point.x - 2, y: point.y - 2, width: 4, height: 4))
            }
            label(ctx, heading, at: CGPoint(x: legendX + 24, y: 14), size: 9)
        }
    }
}

let summaryURL = URL(fileURLWithPath: "docs/paper/study_summary.json")
if FileManager.default.fileExists(atPath: summaryURL.path) {
    try renderStudy(JSONDecoder().decode(StudySummary.self, from: Data(contentsOf: summaryURL)))
}
