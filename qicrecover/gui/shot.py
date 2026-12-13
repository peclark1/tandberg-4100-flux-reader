"""Headless self-test: drive the GUI through setup, survey and re-reads against the simulator and save
screenshots.  QT_QPA_PLATFORM=offscreen python -m qicrecover.gui --sim --speedup 3000 --screenshot out/prefix"""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication


def drive_screenshot(w, prefix):
    seq = []

    def shot(name):
        w.grab().save(f"{prefix}_{name}.png")
        print("saved", f"{prefix}_{name}.png", flush=True)

    def wait_idle(then, tries=[0]):
        if w.busy or w.map_pending:
            QTimer.singleShot(200, lambda: wait_idle(then))
        else:
            QTimer.singleShot(600, then)

    def s1():
        w.wp_check.setChecked(True)
        w.do_setup()
        wait_idle(s2)

    def s2():
        w.run_action("survey")
        QTimer.singleShot(int(__import__("os").environ.get("SHOT_SURVEY_MS", "1500")), lambda: (shot("2_survey_running"), wait_idle(s3)))

    def s3():
        shot("3_surveyed")
        w.steps.setCurrentRow(2)
        regs = (w.map.data or {}).get("regions") or []
        if regs:
            r = max(regs, key=lambda r: r["blocks"])
            w.map.selected = r["id"]
            w.show_region(r)
        QTimer.singleShot(300, lambda: (shot("4_map"), s4()))

    def s4():
        w.steps.setCurrentRow(3)
        w.rest.setValue(5)
        w.rev_rest.setValue(5)
        w.budget.setValue(2)
        w.do_plan()
        wait_idle(s5)

    def s5():
        shot("5_plan")
        w.steps.setCurrentRow(4)
        w.run_action("run_plan")
        wait_idle(s6)

    def s6():
        w.request_map()
        QTimer.singleShot(800, lambda: (shot("6_after_rereads"), QApplication.instance().quit()))

    def start():
        if not w.conn.is_connected():
            QTimer.singleShot(200, start)
            return
        shot("1_start")
        s1()

    QTimer.singleShot(500, start)
