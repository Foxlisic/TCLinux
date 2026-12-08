"""ThreadUI: вопросы из рабочего потока уходят в GUI-поток и возвращаются; отмена останавливает поток.
Qt подменён заглушкой — проверяется только межпоточная механика."""
import os, sys, threading, time, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
for m in ["PySide6", "PySide6.QtCore", "PySide6.QtWidgets"]:
    sys.modules.setdefault(m, types.ModuleType(m))
for m in ["PySide6.QtCore", "PySide6.QtWidgets"]:
    sys.modules[m].__getattr__ = lambda n: type(n, (), {})
import bg, fileops as fo

ui = bg.ThreadUI("t", ask_overwrite=lambda s, d, a, b: f"answer:{s}->{d}")
out = {}
def worker():
    out["ans"] = ui.ask_overwrite("a", "b", None, None)
    try:
        for i in range(1000):
            ui.progress("x", i, 1000); time.sleep(0.001)
        out["fin"] = "completed"
    except fo.Cancelled:
        out["fin"] = "cancelled"
t = threading.Thread(target=worker); t.start()
# «GUI-цикл»: забираем вопрос, отвечаем, потом жмём «Отмена»
deadline = time.time() + 5
while time.time() < deadline and "ans" not in out:
    c = ui.take_call()
    if c:
        fn, ev, box = c; box["v"] = fn(); ev.set()
    time.sleep(0.005)
assert out["ans"] == "answer:a->b", out
time.sleep(0.05); ui.cancel.set(); t.join(2)
assert out["fin"] == "cancelled" and 0 < ui.done < 999, (out, ui.done)
# GUI перестал ждать (отмена с abandon) — вопрос из потока сразу даёт Cancelled, поток не виснет
ui2 = bg.ThreadUI("t")
res = {}
def w2():
    try: ui2.call_gui(lambda: "never"); res["r"] = "answered"
    except fo.Cancelled: res["r"] = "cancelled"
t2 = threading.Thread(target=w2); t2.start(); time.sleep(0.05)
ui2.detached = True; t2.join(2)
assert res.get("r") == "cancelled" and not t2.is_alive()
ui3 = bg.ThreadUI("t"); ui3.detached = True
try: ui3.call_gui(lambda: 1); assert 0
except fo.Cancelled: pass
print("bg ok")
