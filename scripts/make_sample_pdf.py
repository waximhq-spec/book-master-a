"""Build a small original sample book PDF for trying the app (and for the tests).

    python scripts/make_sample_pdf.py [out.pdf] [--no-bookmarks]

Needs reportlab (pip install reportlab); the app itself does not.
"""

import sys

from reportlab.lib.pagesizes import A5
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

CHAPTERS = [
    ("Chapter 1: Why Small Steps Win", [
        "Most people overestimate what they can change in a week and underestimate what they can change in a year. "
        "The author argues that durable change comes from steps so small they feel almost trivial.",
        "Consider a study of 200 office workers who were asked to walk for two minutes after lunch. After twelve weeks, "
        "74 percent were still walking, and most had extended the walk to fifteen minutes on their own.",
        "The key claim is that consistency builds identity. Each repetition is a vote for the kind of person you want to become.",
        "Motivation, by contrast, is unreliable. It rises and falls with mood, sleep and circumstance, so a plan that depends on it fails on bad days.",
    ]),
    ("Chapter 2: The Habit Loop", [
        "Every habit follows a loop of cue, routine and reward. The cue triggers the behaviour, the routine is the behaviour itself, "
        "and the reward teaches the brain that the loop is worth repeating.",
        "A bakery owner named Maria noticed she ate pastries every afternoon at three. The cue was not hunger but boredom during a quiet hour.",
        "When she replaced the pastry with a five-minute phone call to a friend, the craving faded within a month, because the real reward was social contact.",
        "The author stresses an important nuance: you cannot delete a habit loop, you can only redirect it. Old cues remain and can return under stress.",
    ]),
    ("Chapter 3: Designing Your Environment", [
        "Environment shapes behaviour more than willpower does. People who keep fruit on the counter eat more fruit than people who keep it in a drawer.",
        "In one hospital cafeteria, moving water to eye level near the till raised water sales by 25 percent and cut soda sales by 11 percent.",
        "The practical rule is to make good habits obvious and easy, and bad habits invisible and difficult.",
        "Friction works in both directions. Adding twenty seconds of effort to a bad habit, such as unplugging the television, is often enough to break it.",
    ]),
    ("Chapter 4: Identity and Long-Term Change", [
        "The final chapter connects the earlier ideas. Small steps, redesigned loops and supportive environments all serve a deeper goal: a new identity.",
        "The author distinguishes outcome goals, such as losing ten kilograms, from identity goals, such as becoming someone who moves every day.",
        "Outcome goals end when they are reached, which is why many people relapse after a race or a diet. Identity goals keep shaping choices afterwards.",
        "The author admits limits: identity change is slow, and social pressure from friends and family can pull people back toward old patterns.",
    ]),
]


def main():
    out = next((a for a in sys.argv[1:] if not a.startswith("--")), "sample-book.pdf")
    marks = "--no-bookmarks" not in sys.argv
    ss = getSampleStyleSheet()
    story = [Paragraph("Small Steps, Big Change", ss["Title"]), Paragraph("by A. Sample (an original demo text)", ss["Normal"]),
             PageBreak()]

    class Mark(Paragraph):
        def __init__(self, text, key, style):
            super().__init__(text, style)
            self.key = key

        def draw(self):
            super().draw()
            if marks:
                self.canv.bookmarkPage(self.key)
                self.canv.addOutlineEntry(self.text, self.key, level=0)

    for i, (title, paras) in enumerate(CHAPTERS):
        story.append(Mark(title, f"c{i}", ss["Heading1"]))
        for rep in range(3):  # make each chapter span a few pages
            for p in paras:
                story += [Paragraph(p if rep == 0 else f"{p} (Revisited, point {rep + 1}.)", ss["BodyText"]), Spacer(1, 6)]
        story.append(PageBreak())
    SimpleDocTemplate(out, pagesize=A5, title="Small Steps, Big Change", author="A. Sample").build(story)
    print(out)


if __name__ == "__main__":
    main()
