"""Headless self-test: walk the wizard through every step against the simulator and save screenshots.
    QT_QPA_PLATFORM=offscreen python -m qicrecover.gui --sim --speedup 300 --screenshot out/prefix
Set SHOT_DARK=1 for a dark palette."""
import os

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


def dark(app):
    app.setStyle("Fusion")
    p = QPalette()
    for role, c in ((QPalette.Window, "#2b2b2b"), (QPalette.WindowText, "#e8e6df"), (QPalette.Base, "#232323"),
                    (QPalette.AlternateBase, "#2e2e2e"), (QPalette.Text, "#e8e6df"), (QPalette.Button, "#3a3a3a"),
                    (QPalette.ButtonText, "#e8e6df"), (QPalette.Highlight, "#D85A30"),
                    (QPalette.HighlightedText, "#ffffff"), (QPalette.ToolTipBase, "#3a3a3a"),
                    (QPalette.ToolTipText, "#e8e6df")):
        p.setColor(role, QColor(c))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor("#77756f"))
    p.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#77756f"))
    app.setPalette(p)


def drive_screenshot(w, prefix):
    if os.environ.get("SHOT_DARK"):
        dark(QApplication.instance())
    w.resize(1600, 1000)

    def shot(name):
        w.grab().save(f"{prefix}_{name}.png")
        print("saved", f"{prefix}_{name}.png", flush=True)

    def when(cond, then, every=100):
        if cond():
            then()
        else:
            QTimer.singleShot(every, lambda: when(cond, then, every))

    idle = lambda: not w.busy and not w.map_pending  # noqa: E731

    def step_setup():
        shot("1_setup")
        w.wp_check.setChecked(True)
        w.do_setup()
        when(idle, lambda: QTimer.singleShot(400, step_survey))

    def step_survey():
        w.on_next()
        w.run_action("survey")
        when(lambda: w.activity.feed.count() >= 3, lambda: (shot("2_survey_running"),
                                                           when(idle, lambda: QTimer.singleShot(600, step_map))))

    def step_map():
        shot("3_survey_done")
        w.on_next()
        regs = (w.map.data or {}).get("regions") or []
        if regs:
            r = max(regs, key=lambda r: r["blocks"])
            w.map.selected = r["id"]
            w.show_region(r)
            w.map.update()
        QTimer.singleShot(400, lambda: (shot("4_map"), step_plan()))

    def step_plan():
        w.on_next()
        w.rest.setValue(5)
        w.rev_rest.setValue(5)
        w.budget.setValue(2)
        w.do_plan()
        when(idle, lambda: QTimer.singleShot(400, step_reread))

    def step_reread():
        shot("5_plan")
        w.on_next()
        w.run_action("run_plan")
        when(lambda: w.activity.n_ok + w.activity.n_fail >= 30 and w.activity.strip.strip is not None
             and w.activity.phase in ("reread", "position"),
             lambda: (shot("6_rereading"), when(idle, lambda: QTimer.singleShot(600, step_export))), every=20)

    def step_export():
        shot("7_rereads_done")
        w.on_next()
        w.run_action("export")
        when(idle, lambda: QTimer.singleShot(400, lambda: (shot("8_export"), QApplication.instance().quit())))

    when(lambda: w.conn.is_connected() and w.summary, lambda: QTimer.singleShot(300, step_setup))
