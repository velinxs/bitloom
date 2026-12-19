"""Draws docs/explainer.mp4, the short animation in the README.

Needs Manim (https://www.manim.community). From this folder:
    manim -qh --fps 30 explainer.py Explainer
"""

import random

from manim import *

BACK, INK, SOFT = "#0f172a", "#f1f5f9", "#94a3b8"
SLOW, GOOD, BAD = "#f59e0b", "#22c55e", "#ef4444"
config.background_color = BACK
Text.set_default(font="Noto Sans", color=INK)


class Explainer(Scene):
    """Eight short parts. Each one has a single sentence at the top."""

    def say(self, words, wait=0.0):
        """Replace the sentence at the top of the screen."""
        new = Text(words, font_size=44, weight=BOLD)
        if new.width > 12.6:  # the screen is 14.2 units wide
            new.scale_to_fit_width(12.6)
        new.to_edge(UP, buff=0.7)
        old = getattr(self, "sentence", None)
        self.play(*([FadeOut(old, shift=UP * 0.3)] if old else []), FadeIn(new, shift=UP * 0.3), run_time=0.6)
        self.sentence = new
        if wait:
            self.wait(wait)

    def construct(self):
        self.slow_part()
        self.why_slow()
        self.gates()
        self.low_level()
        self.many_versions()
        self.stopwatch()
        self.try_again()
        self.result()

    def slow_part(self):
        """A program drawn as a bar of time. Nearly all of it is one slow part."""
        self.say("Your program has a slow part.")
        fast = Rectangle(width=1.0, height=1.1, fill_color=SOFT, fill_opacity=1, stroke_width=0)
        slow = Rectangle(width=9.0, height=1.1, fill_color=SLOW, fill_opacity=1, stroke_width=0)
        bar = VGroup(fast, slow).arrange(RIGHT, buff=0.06)
        label = Text("the slow part", font_size=34, color=BACK, weight=BOLD).move_to(slow)
        time = Text("time your program takes", font_size=28, color=SOFT).next_to(bar, DOWN, buff=0.5)
        self.play(GrowFromEdge(bar, LEFT), run_time=1.4)
        self.play(FadeIn(label), FadeIn(time), run_time=0.5)
        self.wait(1.5)
        self.play(FadeOut(VGroup(bar, label, time)), run_time=0.5)

    def why_slow(self):
        """Search the same row of letters twice: one letter at a time, then eight at a time."""
        letters = "the cat sat on a mat by a virus.".replace(" ", "·")  # 32 letters

        def row(height):
            cells = VGroup(*[VGroup(
                Square(0.38, stroke_color="#334155", stroke_width=1.5),
                Text(c, font_size=22)) for c in letters]).arrange(RIGHT, buff=0)
            return cells.move_to(UP * height)

        self.say("Simple code looks at one letter at a time.")
        top = row(1.0)
        self.play(FadeIn(top), run_time=0.5)
        one = Square(0.38, stroke_color=SLOW, stroke_width=6).move_to(top[0])
        self.play(Create(one), run_time=0.2)
        for i in range(1, 14):
            one.move_to(top[i])
            self.wait(0.16)
        self.say("Fast code looks at many at once.")
        bottom = row(-1.2)
        self.play(FadeIn(bottom), run_time=0.4)
        many = Rectangle(width=0.38 * 8, height=0.46, stroke_color=GOOD, stroke_width=6)
        many.move_to(VGroup(*bottom[0:8]))
        self.play(Create(many), run_time=0.2)
        for i in range(8, 32, 8):
            self.wait(0.4)
            many.move_to(VGroup(*bottom[i:i + 8]))
        done = Text("done!", font_size=32, color=GOOD, weight=BOLD).next_to(bottom, DOWN, buff=0.35)
        still = Text("still going...", font_size=32, color=SLOW).next_to(top, DOWN, buff=0.35)
        self.play(FadeIn(done), FadeIn(still), run_time=0.4)
        self.wait(1.8)
        self.play(FadeOut(VGroup(top, bottom, one, many, done, still)), run_time=0.5)

    def gates(self):
        """Find "virus" in 24 letters: three yes/no questions per position, then AND them.

        The rows of answers are worked out from the text here, not typed in by hand.
        """
        text = "a van via rome, a virus."
        size = 0.46

        def cells(marks, colors):
            return VGroup(*[VGroup(Square(size, stroke_color="#334155", stroke_width=1.5),
                                   Text(m, font_size=27, color=c)) for m, c in zip(marks, colors)]
                          ).arrange(RIGHT, buff=0)

        self.say("How? Ask every letter at the same moment.")
        letters = cells([c.replace(" ", "·") for c in text], [INK] * 24).move_to(RIGHT * 1.1 + UP * 1.75)
        self.play(FadeIn(letters), run_time=0.5)
        rows, answers = VGroup(), []
        for j, (question, wanted) in enumerate((("is it a v?", "v"), ("next an i?", "i"), ("then an r?", "r"))):
            yes = [text[i + j:i + j + 1] == wanted for i in range(24)]
            answers.append(yes)
            row = cells(["1" if y else "0" for y in yes], [GOOD if y else "#64748b" for y in yes])
            row.next_to(letters, DOWN, buff=0.3 + j * 0.72)
            name = Text(question, font_size=28, color=SOFT).next_to(row, LEFT, buff=0.3)
            rows.add(VGroup(name, row))
            # The whole row appears in one step, because the chip answers it in one step.
            self.play(FadeIn(name), FadeIn(row), run_time=0.5)
            self.wait(0.9)
        self.say("1 means yes. 0 means no.", 1.0)
        self.say("An AND gate keeps a spot only if all say yes.")
        final = [all(a[i] for a in answers) for i in range(24)]
        last = cells(["1" if y else "0" for y in final], [BACK if y else "#64748b" for y in final])
        last.next_to(rows, DOWN, buff=0.75).align_to(letters, LEFT)
        for cell, y in zip(last, final):
            if y:
                cell[0].set_fill(GOOD, 1).set_stroke(GOOD)
        name = Text("AND", font_size=30, color=GOOD, weight=BOLD).next_to(last, LEFT, buff=0.3)
        arrow = Arrow(rows.get_bottom() + RIGHT, last.get_top() + RIGHT * (rows.get_center()[0] + 1 - last.get_center()[0]),
                      buff=0.08, color=GOOD, stroke_width=5)
        self.play(GrowArrow(arrow), FadeIn(name), FadeIn(last), run_time=0.8)
        at = final.index(True)
        found = SurroundingRectangle(VGroup(*letters[at:at + 5]), color=GOOD, stroke_width=5, buff=0.04)
        self.play(Create(found), run_time=0.5)
        self.wait(2.2)
        self.play(FadeOut(VGroup(letters, rows, last, name, arrow, found)), run_time=0.5)

    def low_level(self):
        """The same steps beside the real CPU instructions that the pattern engine uses."""
        self.say("Low-level code spells those steps out.")
        table = VGroup()
        for plain, real in (("grab 64 letters", "_mm512_loadu_si512"),
                            ("look up yes or no for all 64", "_mm512_shuffle_epi8"),
                            ("AND the answers", "_mm512_and_si512"),
                            ("any spots left?", "_mm512_test_epi8_mask")):
            table.add(VGroup(Text(plain, font_size=32),
                             Text(real, font="DejaVu Sans Mono", font_size=27, color=GOOD)))
        for i, (plain, real) in enumerate(table):
            plain.move_to(LEFT * 5.8 + UP * (1.5 - i * 0.95), aligned_edge=LEFT)
            real.move_to(RIGHT * 0.9 + UP * (1.5 - i * 0.95), aligned_edge=LEFT)
            self.play(FadeIn(plain, shift=RIGHT * 0.2), FadeIn(real, shift=RIGHT * 0.2), run_time=0.45)
            self.wait(0.55)
        note = Text("Each line is about one instruction. It does all 64 letters at once.",
                    font_size=27, color=SOFT).to_edge(DOWN, buff=0.8)
        self.play(FadeIn(note), run_time=0.4)
        self.wait(2.4)
        self.say("Fast, but easy to get wrong.", 1.8)
        self.play(FadeOut(VGroup(table, note)), run_time=0.5)

    def many_versions(self):
        """A grid of small cards, one per version. The judge marks each one.

        Wrong answers are drawn as rare because they are. The real engine stops when it
        meets one, since it means the engine has a bug.
        """
        self.say("So Bitloom writes over 100 versions.")
        rng = random.Random(4)
        cards = VGroup(*[RoundedRectangle(width=0.82, height=0.52, corner_radius=0.08, stroke_color=SOFT,
                                          stroke_width=2, fill_color="#1e293b", fill_opacity=1)
                         for _ in range(112)]).arrange_in_grid(8, 14, buff=0.07)
        cards.scale_to_fit_height(4.5).shift(DOWN * 0.35)
        self.play(LaggedStart(*[FadeIn(c, scale=0.5) for c in cards], lag_ratio=0.015), run_time=2.2)
        self.wait(0.6)

        self.say("A judge tests every one against your code.")
        keep = {17, 46, 73, 101}
        wrong = set(rng.sample([i for i in range(112) if i not in keep], 3))
        key = VGroup(*[VGroup(Square(0.26, fill_color=c, fill_opacity=1, stroke_width=0),
                              Text(t, font_size=28)).arrange(RIGHT, buff=0.18)
                       for c, t in ((BAD, "wrong answer"), ("#475569", "too slow"), (GOOD, "right and fast"))])
        key.arrange(RIGHT, buff=0.9).to_edge(DOWN, buff=0.45)
        self.play(FadeIn(key), run_time=0.4)
        marks = []
        for i, card in enumerate(cards):
            color = GOOD if i in keep else BAD if i in wrong else "#475569"
            marks.append(card.animate.set_fill(color, 1).set_stroke(color))
        self.play(LaggedStart(*marks, lag_ratio=0.02), run_time=3.2)
        self.wait(1.2)
        self.play(*[FadeOut(c) for i, c in enumerate(cards) if i not in keep], FadeOut(key), run_time=0.7)
        self.best = VGroup(*[cards[i] for i in sorted(keep)])

    def stopwatch(self):
        """Why versions are timed and not guessed at, using the shared-XOR experiment.

        Sharing cut about 381 steps to about 200, yet the first shared version of each
        circuit was only 9% faster (median of nine contests, scratch/shared-xors).
        """
        self.play(self.best.animate.set_opacity(0), run_time=0.2)
        self.say("Why not just guess which one is fastest?")
        left, full = LEFT * 2.2, 7.6

        def pair(title, share, words, height):
            """A grey bar for the old version, and a coloured one for the new version."""
            old = Rectangle(width=full, height=0.42, fill_color="#475569", fill_opacity=1, stroke_width=0)
            new = Rectangle(width=full * share, height=0.42, fill_color=GOOD, fill_opacity=1, stroke_width=0)
            old.move_to(left + UP * height, aligned_edge=LEFT)
            new.move_to(left + UP * (height - 0.52), aligned_edge=LEFT)
            name = Text(title, font_size=32).move_to(LEFT * 5.9 + UP * (height - 0.26), aligned_edge=LEFT)
            result = Text(words, font_size=28, color=GOOD).next_to(new, DOWN, buff=0.15, aligned_edge=LEFT)
            return VGroup(name, old, new, result)

        steps = pair("steps to do", 200 / 381, "about half the steps", 1.6)
        time = pair("real time", 0.91, "only 9% faster", -0.7)
        self.play(FadeIn(steps), run_time=0.6)
        self.wait(1.4)
        self.play(FadeIn(time), run_time=0.6)
        self.wait(2.0)
        self.say("Chips surprise you, so it uses a stopwatch.")
        note = Text("Every version runs many times on real data. The middle time counts.",
                    font_size=27, color=SOFT).to_edge(DOWN, buff=0.6)
        self.play(FadeIn(note), run_time=0.4)
        self.wait(2.4)
        self.play(FadeOut(VGroup(steps, time, note)), run_time=0.4)
        self.play(self.best.animate.set_opacity(1), run_time=0.3)

    def try_again(self):
        """The survivors become bars of time. Each round changes them, and they get shorter."""
        self.say("It tweaks the best ones and tries again.")
        self.play(self.best.animate.arrange(DOWN, buff=0.35).scale(1.1).move_to(LEFT * 5 + DOWN * 0.4), run_time=0.9)
        lengths = [[8.2, 7.1, 8.8, 7.7], [6.6, 5.4, 7.2, 5.9], [4.6, 4.9, 3.6, 5.1], [3.4, 2.4, 3.1, 2.8]]

        def bars(row):
            return VGroup(*[Rectangle(width=w, height=0.42, fill_color=GOOD, fill_opacity=0.85, stroke_width=0)
                            .next_to(card, RIGHT, buff=0.35) for w, card in zip(row, self.best)])

        now = bars(lengths[0])
        count = Text("round 1", font_size=30, color=SOFT).to_edge(DOWN, buff=0.6)
        self.play(*[GrowFromEdge(b, LEFT) for b in now], FadeIn(count), run_time=0.8)
        for number, row in enumerate(lengths[1:], 2):
            label = Text(f"round {number}", font_size=30, color=SOFT).to_edge(DOWN, buff=0.6)
            self.wait(0.3)
            self.play(Transform(now, bars(row)), Transform(count, label), run_time=0.8)
        self.wait(0.4)
        self.say("The fastest correct one wins.")
        self.play(*[FadeOut(VGroup(self.best[i], now[i])) for i in (0, 2, 3)],
                  Indicate(VGroup(self.best[1], now[1]), color=GOOD, scale_factor=1.1), run_time=1.0)
        self.wait(0.8)
        self.play(FadeOut(VGroup(self.best[1], now[1], count)), run_time=0.4)

    def result(self):
        """The measured log-tool times, with both bars drawn to the same scale."""
        self.say("Same answers. Much less waiting.")
        left = LEFT * 5.2
        scale = 10.4 / 6.35  # screen units per second
        before = Rectangle(width=6.35 * scale, height=0.8, fill_color=SLOW, fill_opacity=1, stroke_width=0)
        after = Rectangle(width=0.07 * scale, height=0.8, fill_color=GOOD, fill_opacity=1, stroke_width=0)
        before.move_to(left + UP * 0.75, aligned_edge=LEFT)
        after.move_to(left + DOWN * 0.95, aligned_edge=LEFT)
        first = Text("before: 6.35 seconds", font_size=32).next_to(before, UP, buff=0.18, aligned_edge=LEFT)
        second = Text("after: 0.07 seconds", font_size=32).next_to(after, UP, buff=0.18, aligned_edge=LEFT)
        note = VGroup(*[Text(t, font_size=26, color=SOFT) for t in (
            "A log tool we built to be slow for this test.",
            "An AI agent fixed it, using Bitloom for two of its four parts.")])
        note.arrange(DOWN, buff=0.15).to_edge(DOWN, buff=0.5)
        self.play(FadeIn(first), FadeIn(note), run_time=0.4)
        self.play(GrowFromEdge(before, LEFT), run_time=2.2, rate_func=linear)
        self.play(FadeIn(second), GrowFromEdge(after, LEFT), run_time=0.3)
        self.wait(3.0)
        self.play(FadeOut(VGroup(before, after, first, second, note, self.sentence)), run_time=0.5)
        name = Text("Bitloom", font_size=96, weight=BOLD)
        line = Text("Makes slow code faster without changing what it does.", font_size=34, color=SOFT)
        rest = Text("If nothing beats your code, you keep your code.", font_size=30, color=GOOD)
        VGroup(name, line, rest).arrange(DOWN, buff=0.45)
        self.play(FadeIn(name, shift=UP * 0.3), run_time=0.6)
        self.play(FadeIn(line), run_time=0.5)
        self.play(FadeIn(rest), run_time=0.5)
        self.wait(2.8)
