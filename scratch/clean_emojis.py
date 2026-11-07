"""Script to strip emojis and clean up all remaining pages for presentation quality."""
import pathlib

ROOT = pathlib.Path(r"c:\Users\tharu\Music\Nuclear Launch Codes\agentic-factory-recovery")

# ============================================================
# 1. baseline.py
# ============================================================
p_baseline = ROOT / "coe/dashboard/pages/baseline.py"
t = p_baseline.read_text(encoding="utf-8")
t = t.replace("# ⚙️ Baseline Schedule", "# Production Schedule")
t = t.replace('"📊 Gantt Chart"', '"Gantt Chart"')
t = t.replace('"🔧 Machine Utilization"', '"Machine Utilization"')
t = t.replace('"👷 Worker Assignments"', '"Worker Assignments"')
t = t.replace('"📅 Job Timeline"', '"Job Timeline"')
t = t.replace('"📋 Version History"', '"Version History"')
t = t.replace("## 📊 Interactive Gantt Chart", "## Production Gantt Chart")
t = t.replace("🔍 Filter Options", "Filter Options")
t = t.replace("### 📊 Schedule Statistics", "### Schedule Statistics")
t = t.replace("## 🔧 Machine Utilization Analysis", "## Machine Utilization Analysis")
t = t.replace("## 👷 Worker Assignment Analysis", "## Worker Assignment Analysis")
t = t.replace("## 📅 Job Timeline", "## Job Timeline")
t = t.replace("### 📅 Job Deadlines by Day", "### Job Deadlines by Day")
t = t.replace("## 📋 Schedule Version History", "## Schedule Version History")
t = t.replace("🟢 ACTIVE", "ACTIVE")
t = t.replace("⚪ Historical", "Historical")
t = t.replace(" · 🔙 Rolled back", " · Rolled back")
t = t.replace('<div style="font-size: 3rem; margin-bottom: 1rem;">📋</div>', '')
p_baseline.write_text(t, encoding="utf-8")
print("Cleaned baseline.py")

# ============================================================
# 2. disruption.py
# ============================================================
p_disrupt = ROOT / "coe/dashboard/pages/disruption.py"
t = p_disrupt.read_text(encoding="utf-8")
t = t.replace("# 💥 Disruption Simulator", "# Disruption Simulator")
t = t.replace("## 📊 Current Schedule", "## Current Schedule")
t = t.replace('"🔧 Machine Failure"', '"Machine Failure"')
t = t.replace('"👷 Worker Absence"', '"Worker Absence"')
t = t.replace('"🧪 Material Shortage"', '"Material Shortage"')
t = t.replace('status_dot = "🔴" if is_down else "🟢"', 'status_dot = "●" if is_down else "●"')
t = t.replace('status_dot = "🟡" if is_absent else "🟢"', 'status_dot = "●" if is_absent else "●"')
t = t.replace("### ⚡ Actions", "### Actions")
t = t.replace('<span style="font-size: 1.5rem;">💥</span>', '')
t = t.replace('<span style="font-size: 1.5rem;">🔧</span>', '')
t = t.replace('<span style="font-size: 1.5rem;">🚫</span>', '')
t = t.replace('<span style="font-size: 1.5rem;">✅</span>', '')
t = t.replace('<span style="font-size: 1.5rem;">📦</span>', '')
t = t.replace('"🔴 Mark Machine DOWN"', '"Mark Machine Down"')
t = t.replace('"🟢 Restore Machine"', '"Restore Machine"')
t = t.replace('"🟡 Mark ABSENT"', '"Mark Worker Absent"')
t = t.replace('"🟢 Worker Return"', '"Mark Worker Returned"')
t = t.replace('"⚠️ Report SHORTAGE"', '"Report Shortage"')
t = t.replace("### 🎯 Impact Preview", "### Impact Preview")
t = t.replace("### 🔄 Re-planned Schedule", "### Re-planned Schedule")
t = t.replace("### ⚡ Report Shortage", "### Report Material Shortage")
t = t.replace("## 📋 Quick Reference — Disruption Types", "## Disruption Reference Matrix")
t = t.replace("💥 Machine Failure", "Machine Failure")
t = t.replace("🚫 Worker Absence", "Worker Absence")
t = t.replace("📦 Material Shortage", "Material Shortage")
t = t.replace("🧪 ", "")
t = t.replace("✅ ", "")
t = t.replace("❌ ", "")
t = t.replace("⚠️ ", "")
t = t.replace("🎉 ", "")
# Remove st.balloons() calls so the presentation remains professional
t = t.replace("st.balloons()", "# balloons omitted for professional presentation")
p_disrupt.write_text(t, encoding="utf-8")
print("Cleaned disruption.py")

# ============================================================
# 3. recovery.py
# ============================================================
p_recov = ROOT / "coe/dashboard/pages/recovery.py"
t = p_recov.read_text(encoding="utf-8")
t = t.replace("# 🤖 Recovery Pipeline", "# AI Recovery Pipeline")
t = t.replace("## 🏗️ Pipeline Architecture", "## Pipeline Architecture")
t = t.replace("## ⚡ Current Disruptions Detected", "## Active Disruptions Detected")
t = t.replace("## 💬 Describe the Disruption", "## Disruption Narrative")
t = t.replace("💡 Example Disruption Narratives:", "Example Disruption Narratives:")
t = t.replace("🔧 Machine Failure", "Machine Failure")
t = t.replace("👷 Worker Absence", "Worker Absence")
t = t.replace("📦 Material Shortage", "Material Shortage")
t = t.replace("💥 Combined Disruption", "Combined Disruption")
t = t.replace("🗣️ Disruption Narrative Received", "Disruption Narrative Received")
t = t.replace('"🤖 Running recovery pipeline…"', '"Executing recovery pipeline..."')
t = t.replace("✅ Recovery finished", "Recovery finished")
t = t.replace("## 📊 Schedule Impact Analysis", "## Schedule Impact Analysis")
t = t.replace("## 📝 AI Recovery Explanation", "## Recovery Explanation & Root Cause")
t = t.replace("## 🔄 Schedule Transition Animation", "## Schedule Transition Animation")
t = t.replace('<span style="font-size: 2rem;">⚠️</span>', '')
t = t.replace('<span style="font-size: 2rem;">🧠</span>', '')

# Clean node labels in recovery.py
old_nodes = '''_NODE_LABELS: dict[str, tuple[str, str]] = {
    "entry": ("🚀", "Initializing recovery pipeline"),
    "translate": ("🔄", "LLM translating disruption narrative"),
    "ingest": ("📥", "Ingesting telemetry data into DB"),
    "machine_agent": ("🔧", "Machine Agent — investigating machine status"),
    "production_agent": ("📊", "Production Agent — analyzing production constraints"),
    "inventory_agent": ("📦", "Inventory Agent — checking materials & stock"),
    "worker_agent": ("👷", "Worker Agent — assessing worker availability"),
    "strategy": ("📋", "LLM formulating recovery strategy"),
    "manager_compile": ("⚙️", "Manager compiling strategy for solver"),
    "solve_node": ("🧮", "CP-SAT solving schedule (~2 min on factory scale)"),
    "gate_node": ("🚪", "Quality gate — validating solution"),
    "commit_node": ("💾", "Committing recovery schedule to DB"),
    "verify_node": ("✅", "Verifying schedule integrity"),
    "explain_node": ("📝", "LLM generating explanation"),
    "quantum_shadow": ("⚛️", "Quantum shadow computing QAOA benchmark"),
}'''

new_nodes = '''_NODE_LABELS: dict[str, tuple[str, str]] = {
    "entry": ("[ENTRY]", "Initializing recovery pipeline"),
    "translate": ("[TRANSLATE]", "LLM translating disruption narrative"),
    "ingest": ("[INGEST]", "Ingesting telemetry data into DB"),
    "machine_agent": ("[MACHINE]", "Machine Agent — investigating machine status"),
    "production_agent": ("[PRODUCTION]", "Production Agent — analyzing production constraints"),
    "inventory_agent": ("[INVENTORY]", "Inventory Agent — checking materials & stock"),
    "worker_agent": ("[WORKER]", "Worker Agent — assessing worker availability"),
    "strategy": ("[STRATEGY]", "LLM formulating recovery strategy"),
    "manager_compile": ("[COMPILE]", "Manager compiling strategy for solver"),
    "solve_node": ("[SOLVE]", "CP-SAT solving schedule (~2 min on factory scale)"),
    "gate_node": ("[GATE]", "Quality gate — validating solution"),
    "commit_node": ("[COMMIT]", "Committing recovery schedule to DB"),
    "verify_node": ("[VERIFY]", "Verifying schedule integrity"),
    "explain_node": ("[EXPLAIN]", "LLM generating explanation"),
    "quantum_shadow": ("[QUANTUM]", "Quantum shadow computing QAOA benchmark"),
}'''

t = t.replace(old_nodes, new_nodes)
# In case of CRLF
t = t.replace(old_nodes.replace("\n", "\r\n"), new_nodes.replace("\n", "\r\n"))

t = t.replace('icon = "✅"', 'icon = "[OK]"')
t = t.replace('icon = "❌"', 'icon = "[FAIL]"')
t = t.replace('icon = "⚠️"', 'icon = "[WARN]"')

p_recov.write_text(t, encoding="utf-8")
print("Cleaned recovery.py")

# ============================================================
# 4. analytics.py
# ============================================================
p_anal = ROOT / "coe/dashboard/pages/analytics.py"
t = p_anal.read_text(encoding="utf-8")
t = t.replace("# 📈 Analytics & Comparison", "# Analytics & Performance")
t = t.replace("## 📋 Version-to-Version Comparison", "## Schedule Version Comparison")
t = t.replace("### 📊 Makespan & Tardiness Across Versions", "### Makespan & Tardiness Across Versions")
t = t.replace("## 🔧 Machine Utilization Deep Dive", "## Machine Utilization Analysis")
t = t.replace("### 🔍 Bottleneck Analysis", "### Bottleneck Analysis")
t = t.replace("## 🔄 Recovery Run Analytics", "## Recovery Run Analytics")
p_anal.write_text(t, encoding="utf-8")
print("Cleaned analytics.py")

# ============================================================
# 5. quantum.py
# ============================================================
p_quant = ROOT / "coe/dashboard/pages/quantum.py"
t = p_quant.read_text(encoding="utf-8")
t = t.replace("# ⚛️ Quantum QAOA Benchmark", "# Quantum QAOA Benchmark")
t = t.replace("## 🔬 Micro-FJSP QUBO Formulation", "## Micro-FJSP QUBO Formulation")
t = t.replace("## ⚡ Circuit Simulation & Statevector Optimization", "## Circuit Simulation & Statevector Optimization")
t = t.replace("## 📊 Classical CP-SAT vs Quantum QAOA", "## Classical CP-SAT vs Quantum QAOA Benchmark")
t = t.replace("## 📈 Approximation Ratio vs Circuit Depth", "## Approximation Ratio vs Circuit Depth")
t = t.replace("## 🧪 Benchmark Summary & Scalability Analysis", "## Benchmark Summary & Scalability Analysis")
t = t.replace("🏆 CP-SAT", "CP-SAT")
t = t.replace("⚛️ QAOA", "QAOA")
t = t.replace("⚡ Speedup", "Speedup")
t = t.replace("🎯 QAOA Gap", "QAOA Gap")
t = t.replace("⚡ ", "")
p_quant.write_text(t, encoding="utf-8")
print("Cleaned quantum.py")

