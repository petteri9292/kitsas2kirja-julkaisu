"""Local release window. All Tk calls stay on the main thread."""
import tkinter as tk
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, ttk
from tkinter.scrolledtext import ScrolledText

from kitsas2kirja.convert import Cancelled, convert
from kitsas2kirja.preflight import analyze


class Window:
    def __init__(self, root):
        self.root = root
        root.title("Kitsas2Kirja 0.7.2")
        root.minsize(630, 510)
        root.configure(background="#f3f6f7")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        self.source, self.target = tk.StringVar(), tk.StringVar()
        self.requests = SimpleQueue()
        self.task = self.reply = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        panel = tk.Frame(root, bg="#f3f6f7", padx=25, pady=20)
        panel.grid(sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(6, weight=1)

        def label(row, text, size=10):
            tk.Label(panel, text=text, bg="#f3f6f7", fg="#153549", font=("Segoe UI", size, "bold")
                     ).grid(row=row, columnspan=2, sticky="w", pady=(8, 4))

        label(0, "Kitsas → Kirja", 21)
        self.normal = []
        for index, (title, var, choose) in enumerate((
            ("Suljettu Kitsas-kopio", self.source, self.browse_source),
            ("Uusi Kirja-tiedosto", self.target, self.browse_target),
        )):
            label(index*2+1, title)
            entry = ttk.Entry(panel, textvariable=var, width=65, state="readonly")
            entry.grid(row=index*2+2, column=0, sticky="ew", padx=(0, 10), ipady=4)
            var.trace_add("write", lambda *_args, field=entry: root.after_idle(field.xview_moveto, 1))
            btn = ttk.Button(panel, text="Selaa…", command=choose)
            btn.grid(row=index*2+2, column=1, sticky="ew", ipady=3)
            self.normal.append(btn)
        self.bar = ttk.Progressbar(panel, mode="indeterminate")
        self.bar.grid(row=5, columnspan=2, sticky="ew", pady=(18, 12))
        self.info = ScrolledText(panel, wrap="word", height=11, width=66, padx=14, pady=12,
                                 relief="flat", fg="#183748", font=("Segoe UI", 10))
        self.info.grid(row=6, columnspan=2, sticky="nsew")
        buttons = ttk.Frame(panel)
        buttons.grid(row=7, columnspan=2, sticky="w", pady=(14, 0))
        self.start_button = ttk.Button(buttons, text="Tarkista ja muunna", command=self.start)
        self.review_button = ttk.Button(buttons, text="Tarkista lähde", command=lambda: self.start(True))
        for button in (self.start_button, self.review_button):
            button.pack(side="left", ipadx=10, ipady=6)
        self.normal += [self.start_button, self.review_button]
        self.reset()
        root.protocol("WM_DELETE_WINDOW", self.close)

    def show(self, text):
        self.info.configure(state="normal")
        self.info.delete("1.0", "end")
        self.info.insert("1.0", text)
        self.info.configure(state="disabled")

    def reset(self):
        self.show("Viimeisin kirjattu tilikausi ja sen alkusaldot siirtyvät Kirjaan.\n\n"
                  "Valitse suljettu .kitsas-kopio ja uusi .kirja-tiedosto. "
                  "Näet siirrettävän kauden painamalla Tarkista lähde. "
                  "Alkuperäinen kirjanpito säilyy ennallaan.")

    def browse_source(self):
        name = filedialog.askopenfilename(parent=self.root, title="Valitse lähde",
                                          filetypes=[("Kitsas", "*.kitsas")])
        if name:
            self.source.set(name)
            self.target.set(str(Path(name).with_suffix(".kirja")))
            self.reset()

    def browse_target(self):
        path = Path(self.target.get() or "kirjanpito.kirja")
        name = filedialog.asksaveasfilename(parent=self.root, title="Valitse uusi nimi",
                                            initialdir=path.parent, initialfile=path.name,
                                            defaultextension=".kirja", confirmoverwrite=False,
                                            filetypes=[("Kirja", "*.kirja")])
        if name:
            self.target.set(name)
            self.reset()

    def confirm(self, preview):
        if not preview.notices:
            return True
        reply = Future()
        self.requests.put((preview, reply))
        return reply.result()

    def start(self, check_only=False):
        if self.task is not None:
            return
        if not self.source.get() or (not check_only and not self.target.get()):
            self.show("Valitse ensin lähde ja muunnokselle kohdenimi.")
            return
        for button in self.normal:
            button.configure(state="disabled")
        self.show("Tarkistetaan lähde ja liitteet…" if check_only else
                  "Tarkistetaan lähde. Jos huomautuksia ei ole, muunnos jatkuu automaattisesti.")
        self.bar.start()
        source = Path(self.source.get())
        self.check_only = check_only
        self.task = (self.pool.submit(analyze, source) if check_only else
                     self.pool.submit(convert, source, Path(self.target.get()), confirm=self.confirm))
        self.root.after(100, self.poll)

    def answer(self, ok):
        if self.reply is None:
            return
        self.start_button.configure(text="Tarkista ja muunna", command=self.start, state="disabled")
        self.review_button.configure(text="Tarkista lähde", command=lambda: self.start(True), state="disabled")
        self.show("Muunnetaan ja täsmäytetään kirjanpitoa…" if ok else "Perutaan…")
        self.bar.start()
        self.reply.set_result(ok)
        self.reply = None
        self.root.after(100, self.poll)

    def poll(self):
        if not self.task.done():
            try:
                preview, self.reply = self.requests.get_nowait()
            except Empty:
                self.root.after(100, self.poll)
                return
            self.bar.stop()
            self.show(preview.text())
            self.start_button.configure(text="Jatka muunnosta", command=lambda: self.answer(True), state="normal")
            self.review_button.configure(text="Peruuta", command=lambda: self.answer(False), state="normal")
            self.review_button.focus_set()
            return
        self.bar.stop()
        task, self.task = self.task, None
        for button in self.normal:
            button.configure(state="normal")
        try:
            result = task.result()
        except Cancelled:
            self.show("Muunnos peruttiin. Kohdetiedostoa ei luotu.")
        except Exception as exc:
            self.show(f"Käsittely keskeytyi.\n\n{exc}")
        else:
            if self.check_only:
                self.show(result.text() + "\n\nTarkistus valmis. Kirja-tiedostoa ei luotu.")
            else:
                checked = result["audit"]
                start, end = checked["period"]
                self.show("Muunnos valmis. Tilit, tositteet, ALV ja liitteet täsmäävät.\n\n"
                          f"Tilikausi {start} – {end}\n"
                          f"Lähdetositteita {checked['vouchers']} · Vientejä {checked['postings']} · "
                          f"Liitteitä {checked['receipt_links']}\n"
                          f"Avausvientejä {checked['opening_lines']} · "
                          f"Toimittaja löytyi {checked['suppliers']} tositteelle.\n"
                          f"{self.target.get()}\n\n"
                          "Säilytä alkuperäinen aineisto. Tarkista Kirjassa kausien lukitus ja uusien "
                          "kirjausten ALV-oletukset.\n" + "\n".join(result["warnings"]))

    def close(self):
        if self.reply is not None:
            self.reply.set_result(False)
        elif self.task is not None:
            return
        self.pool.shutdown(wait=True)
        self.root.destroy()


if __name__ == "__main__":
    app = tk.Tk()
    Window(app)
    app.mainloop()
