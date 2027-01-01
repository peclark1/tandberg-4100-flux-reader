"""Headless self-test: walk the wizard through every step against the simulator and save screenshots.
    QT_QPA_PLATFORM=offscreen python -m qicrecover.gui --sim --speedup 300 --screenshot out/prefix
Set SHOT_DARK=1 for a dark palette."""
import os

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtGui import QColor, QPainter, QPalette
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
    w.resize(int(os.environ.get("SHOT_W", 1440)), int(os.environ.get("SHOT_H", 920)))

    def shot(name):
        img = w.grab()
        for tip in QApplication.topLevelWidgets():          # paint a visible tooltip into the shot
            if tip.metaObject().className() == "QTipLabel" and tip.isVisible():
                p = QPainter(img)
                p.drawPixmap(w.mapFromGlobal(tip.pos()), tip.grab())
                p.end()
        img.save(f"{prefix}_{name}.png")
        print("saved", f"{prefix}_{name}.png", flush=True)

    def hover(then):
        """Hover the worst block of the largest region with still-bad blocks, then shoot."""
        regs = [r for r in (w.map.data or {}).get("regions", []) if r["unrecovered"]] or \
            (w.map.data or {}).get("regions", [])
        if not regs:
            return then()
        r = max(regs, key=lambda r: r["unrecovered"])
        x = (w.map._x(r["start"]) + w.map._x(r["end"])) / 2
        y = w.map._row_y(r["track"]) + w.map._rows()[0] / 2
        rng = w.map._blocks_at(r["track"], x)
        gp = w.map.mapToGlobal(QPoint(int(x), int(y))) + QPoint(12, 12)
        w.on_hover_blocks(r["track"], rng[0], rng[1], gp)
        QTimer.singleShot(700, then)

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
        hover(lambda: (shot("7b_hover"), step_export2()))

    def step_export2():
        w.on_next()
        w.run_action("export")
        when(idle, lambda: QTimer.singleShot(400, lambda: (shot("8_export"), QApplication.instance().quit())))

    # ---- slip scenario: SHOT_SCENARIO=slip with --sim-slip-after N
    def slip_setup():
        w.wp_check.setChecked(True)
        w.do_setup()
        when(idle, lambda: QTimer.singleShot(400, slip_survey))

    def slip_survey():
        w.on_next()
        w.run_action("survey")
        when(lambda: idle() and w.summary.get("slip_lock"), lambda: QTimer.singleShot(600, slip_stopped))

    def slip_stopped():
        shot("slip_1_safety_stop")
        jogs = {"n": 0}

        def one():
            if jogs["n"] >= 6:
                return QTimer.singleShot(400, lambda: (shot("slip_2_after_jogs"), slip_retry()))
            w.manual.length.setCurrentIndex(3)
            w.manual.jog("reverse" if jogs["n"] % 2 == 0 else "forward")
            jogs["n"] += 1
            when(idle, lambda: QTimer.singleShot(150, one))
        one()

    def slip_retry():
        w.manual.retry_btn.click()
        when(lambda: idle() and w.summary.get("survey_complete"),
             lambda: QTimer.singleShot(600, lambda: hover(lambda: (shot("slip_3_resumed_hover"),
                                                                   QApplication.instance().quit()))))

    # ---- manual recovery scenario: SHOT_SCENARIO=manual (use --sim-write-offset 1)
    def man_setup():
        w.wp_check.setChecked(True)
        w.do_setup()
        when(idle, lambda: QTimer.singleShot(300, man_survey))

    def man_survey():
        w.on_next()
        w.run_action("survey")
        when(lambda: idle() and w.summary.get("survey_complete"), lambda: QTimer.singleShot(600, man_open))

    def man_open():
        c = w.map.data["cartridge"]
        regs = [r for r in w.map.data["regions"] if 2500 < r["start"] and r["end"] < c["track_length"] - 2500]
        r = max(regs, key=lambda r: (r["unrecovered"], r["blocks"]))
        w.map.selected = r["id"]
        w.show_region(r)
        w.map.update()
        w.open_recovery()
        QTimer.singleShot(400, lambda: (shot("man_1_open"), man_align()))

    def man_align():
        w.recovery.do_align()
        when(lambda: len(w.recovery.chart.values) >= 2,
             lambda: (shot("man_2_aligning"), when(idle, lambda: QTimer.singleShot(700, man_reread))), every=20)

    def man_reread():
        shot("man_3_aligned")
        w.recovery.passes.setValue(1)
        w.recovery.do_reread()
        when(idle, lambda: QTimer.singleShot(900, lambda: (shot("man_4_reread"), QApplication.instance().quit())))

    # ---- move a spot to the head: SHOT_SCENARIO=move
    def mv_go():
        w.on_next()
        r = max((r for r in w.map.data["regions"] if r["unrecovered"]), key=lambda r: r["start"])
        w.map.selected = r["id"]
        w.show_region(r)
        w.map.update()
        QTimer.singleShot(500, lambda: (w.move_to_selection(), when(idle, lambda: QTimer.singleShot(700, lambda: (
            shot("mv_1_moved"), QApplication.instance().quit())))))

    # ---- several regions read together: SHOT_SCENARIO=span
    def sp_manual():
        w.on_next()
        w.manual_mode.setChecked(True)
        regs = [r for r in w.map.data["regions"] if r["unrecovered"]]
        by = {}
        for r in regs:
            by.setdefault(r["track"], []).append(r)
        t, rs = max(by.items(), key=lambda kv: len(kv[1]))
        rs = sorted(rs, key=lambda r: r["start"])[:3]
        w.map.selected, w.map.extra = rs[0]["id"], [r["id"] for r in rs[1:]]
        w.map.update()
        w.show_span(w.map.picked())
        QTimer.singleShot(900, lambda: (shot("sp_1_picked"), w.recovery.do_reread(),
                                        when(idle, lambda: QTimer.singleShot(900, lambda: (
                                            shot("sp_2_result"), w.recovery.do_reread(),
                                            when(idle, lambda: QTimer.singleShot(900, lambda: (
                                                shot("sp_3_second"), QApplication.instance().quit()))))))))

    # ---- manual mode and "new plan from here": SHOT_SCENARIO=replan
    def rp_setup():
        w.wp_check.setChecked(True)
        w.do_setup()
        when(idle, lambda: QTimer.singleShot(300, rp_survey))

    def rp_survey():
        w.on_next()
        w.run_action("survey")
        when(lambda: idle() and w.summary.get("survey_complete"), lambda: QTimer.singleShot(300, rp_plan))

    def rp_plan():
        w.on_next()
        w.on_next()
        w.do_plan()
        nxt = sp_manual if scen == "span" else mv_go if scen == "move" else rp_manual
        when(idle, lambda: QTimer.singleShot(1200, lambda: (shot("rp_0_plan"), nxt())))

    def rp_manual():
        w.on_next()
        w.manual_mode.setChecked(True)
        QTimer.singleShot(500, lambda: (shot("rp_1_manual"), w.do_replan(),
                                        when(idle, lambda: QTimer.singleShot(500, lambda: (
                                            shot("rp_2_new_plan"), QApplication.instance().quit())))))

    # ---- the "now" bar during a survey: SHOT_SCENARIO=now
    def now_setup():
        w.wp_check.setChecked(True)
        w.do_setup()
        when(idle, lambda: QTimer.singleShot(300, now_survey))

    def now_survey():
        w.on_next()
        w.run_action("survey")
        QTimer.singleShot(2500, lambda: (shot("now_1_moving"), QTimer.singleShot(1, now_wait)))

    def now_wait():
        when(lambda: "decod" in w.now.detail.text() or not w.busy,
             lambda: (shot("now_2_decoding"), QApplication.instance().quit()))

    # ---- condition monitor, quality layer, first look and manual mode: SHOT_SCENARIO=monitor
    #      (use --sim-head-fouling N so the head fouls part-way through)
    def mon_setup():
        from PySide6.QtWidgets import QMessageBox      # headless: answer "Yes" to confirmations (wear budget)
        QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
        w.wp_check.setChecked(True)
        w.do_setup()
        when(idle, lambda: QTimer.singleShot(300, mon_look))

    def mon_look():
        w.on_next()
        w.run_action("first_look")
        when(idle, lambda: QTimer.singleShot(500, lambda: (shot("mon_1_first_look"), mon_survey())))

    def mon_survey():
        w.asked_after_look = True
        w.run_action("survey")
        when(lambda: idle() and w.summary.get("survey_complete"), lambda: QTimer.singleShot(600, mon_quality))

    def mon_quality():
        w.on_next()
        w.set_map_mode("quality")
        when(lambda: idle() and (w.map.data or {}).get("quality"),
             lambda: QTimer.singleShot(500, lambda: (shot("mon_2_quality_layer"), mon_plan())))

    def mon_plan():
        w.on_next()
        w.rest.setValue(5)
        w.rev_rest.setValue(5)
        w.do_plan()
        when(idle, lambda: QTimer.singleShot(300, mon_run))

    def mon_run():
        w.on_next()
        w.run_action("run_plan")
        when(idle, lambda: QTimer.singleShot(600, lambda: (shot("mon_3_after_plan"), mon_manual())))

    def mon_manual():
        if w.summary.get("condition"):
            w.ack_condition()
        w.manual_mode.setChecked(True)
        regs = [r for r in w.map.data["regions"] if r["unrecovered"]]
        t = max({r["track"] for r in regs}, key=lambda t: sum(r["unrecovered"] for r in regs if r["track"] == t))
        w.map.select_track(t)
        w.show_track(t)
        QTimer.singleShot(800, lambda: (shot("mon_4_manual_track"), mon_read()))

    def mon_read():
        w.recovery.do_reread()
        when(idle, lambda: QTimer.singleShot(900, lambda: (shot("mon_5_manual_result"), mon_region())))

    def mon_region():
        regs = [r for r in w.map.data["regions"] if r["unrecovered"]]
        r = max(regs, key=lambda r: r["unrecovered"])
        w.map.selected = r["id"]
        w.show_region(r)
        w.map.update()
        QTimer.singleShot(800, lambda: (shot("mon_6_manual_region"), QApplication.instance().quit()))

    scen = os.environ.get("SHOT_SCENARIO")
    # ---- reopened project: tick SAFE, press Setup once - does it run? SHOT_SCENARIO=restart
    def rs_go():
        w.go(0)
        QTimer.singleShot(300, lambda: (w.wp_check.click(), QTimer.singleShot(200, rs_click)))

    def rs_click():
        print("before click: busy", w.busy, "running", w.running, "enabled", w.setup_btn.isEnabled(), flush=True)
        w.setup_btn.click()
        print("after click: busy", w.busy, "running", w.running, flush=True)
        QTimer.singleShot(1500, lambda: (print("later: busy", w.busy, "ready", w.summary.get("drive_ready"),
                                               flush=True), shot("rs_1"), QApplication.instance().quit()))

    start = {"slip": slip_setup, "manual": man_setup, "monitor": mon_setup, "now": now_setup, "replan": rp_setup, "span": rp_setup, "move": rp_setup, "restart": rs_go}.get(scen, step_setup)
    when(lambda: w.conn.is_connected() and w.summary, lambda: QTimer.singleShot(300, start))
