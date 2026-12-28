# Studies

Much of what a session is used for is a study: several hypotheses for one
observation, designs to compare, settings to bring an error or a run time down,
scenarios, a model fitted to measurements. A study is worth more than its last
answer. You want to see what was tried, why one thing was kept and another
dropped, and what the answer rests on.

Makker shows that for any session, also one that did not set out to be a study.
The agent keeps no log for it and has no tool for it, so nothing is lost when it
forgets, and nothing makes it work in a set way. Everything it does is in the
session's [trace](trace.md), and the study is written from there when you want to see it.

![A waterflood studied in JutulDarcy: five questions as cards, each with its answer and what was tried for it, and lines from one question to those that grew out of it](images/examples/study-dark.jpg#only-dark)
![A waterflood studied in JutulDarcy: five questions as cards, each with its answer and what was tried for it, and lines from one question to those that grew out of it](images/examples/study-light.jpg#only-light)

## What was tried

In the [web UI](web-ui.md), click **Investigation** under **Study** in the overview of the
chat. The study begins with its question and the answer as it stands. Then come:

- **The questions** the work took up, each with what is known of it. The number is the
  order they came in, and a line leads from a question to the one that grew out of it.
- **What was tried** for each: a hypothesis, a design, a method, a setting, a
  scenario, a fix. A row has its name, what it showed, and up to three numbers
  that the alternatives are compared by. A check mark is what was kept, a cross what was
  dropped, a question mark what is not settled, and a dot a result in itself, such as
  one scenario of several.
- **Its pictures**, those the agent made while it worked.
- **Still open**: the questions that are left. **Ask** sends one to the agent. One that
  takes a measurement or a decision of yours has **Answer**, which puts it in the
  message box for you to go on from.

Click a row for the reason, the picture and the steps of the chat that show it,
each with its code and output. **Go on from here** begins a message about it. Click
the name of a column to sort by it.

Beside the chat, the questions stand as an outline. With more room they are cards, as in
the picture: make the panel wider, or give it the whole window with **Maximise** at its
top right.

## What the answer rests on

**Assumptions** lists what was taken to be so without being measured or derived,
and would change the answer: a value, a model, a boundary, something left out.
They stand in three groups, the weightiest first in each: chosen by the agent, taken for
granted (a default nobody chose, a sensor that is thought to read right), and given by
you. On the right is how the answer changed where the session tried it otherwise, or that
nobody did. Click one for the step where it came in, and to have it tested or changed.

**Test them all**, under the list, asks the agent for a sensitivity study: each one that
nobody has tested, varied on its own over a plausible range, and ranked by how much it
changes the answer. The list then has the effect of each.

![The assumptions behind the waterflood, after each was varied on its own: what was assumed on the left, and on the right how recovery and breakthrough changed](images/examples/assumptions-dark.jpg#only-dark)
![The assumptions behind the waterflood, after each was varied on its own: what was assumed on the left, and on the right how recovery and breakthrough changed](images/examples/assumptions-light.jpg#only-light)

The list holds the ones that matter most, ten or so, and only what shows in the
session. A simulator takes much for granted that nobody mentions. **Look for more** asks
the agent to go through the model itself for that, and what it finds is in the list
from then on.

## How it is written

One call to the session's model reads the trace, with long output cut short, and
answers with the questions, the tries and the assumptions, each with the numbers of
the steps that show it. It takes up to a minute, and the lines show as they come. It
costs a few cents with a large model and about one with a small one.

That is done when you open it, and not before: most chats need none. Where the agent
sends you there in a reply, it is written as the turn ends, to be ready at your click.

While the study is open it is kept up to date: after each turn, a call reads only the
steps since the last one, beside the chat and without holding it up. A model that runs on
your computer takes minutes, and the chat waits for it, so there the study is brought up
to date when you click **Update**.

It is a summary by a model, so it can be wrong: the steps under each line are the
record. What you know better, say in the chat ("the cold water is 6 °C, not 10"). The
agent goes on from that, and the study has it with the next update. **Write it again**,
in the menu at its top right, writes it afresh from the whole session. It lies beside
the trace as `study.json`.

In the terminal, `/study` prints it and `/study anew` writes it again.

## To keep or send

**Download**, in the same menu, saves the study as one HTML file: what was tried, the
assumptions, the pictures, and the steps they rest on with their code and output. It opens
in any browser, without Makker. In the terminal, `/study page` does the same.

For a report, a figure for a paper or a page with sliders, ask the agent. It writes the
page as it sees fit, and there is no set form.

What such a page says can be checked in the page itself. The agent links what it states to
the step that shows it (`<a href="#step-12">`) and shows the page with its steps: they
are then in the file, with their code, output and pictures as the trace has them. A step
that ran a script of the session has the script too, as it was then, and the result of a
long run has the code that gave it. A click on the link opens the step. The file carries
all this wherever it is sent.

## Looking back

The agent has one tool to look things up with, `history`. It searches what was
said and run, in this session and in the project's others, and reads any step in
full. That covers what is no longer in the conversation after it was
[compacted](context.md), and the session of last month: "why did we rule out the
wider spacing?" is answered from the record, not from memory. The agent is told which
other sessions the project has, so a new chat can go on from where an earlier one ended.
The steps have the same numbers in `history`, in the study and in a page.

## Questions and next steps

Some things only you can say. The agent asks with `ask_user`, and the question
stands in the chat with the answers it sees, the one it recommends first. Click one, or
write another on the last line. The message box stays free for anything else: a message
sent there is read in place of an answer. The question waits as long as it takes, also
through a restart, or until you stop the turn, and question and answer stay in the chat.
Where nobody can answer (`makker run`, an evaluation, [another agent](mcp.md)), the agent
chooses and says what it chose.

When something follows from what a turn did, a card under the reply says in a sentence or
two where the work stands, and offers up to three requests. A click sends one. Many turns
get no card: what was asked for is done, or the work waits for something that only you
have. In the terminal, the first request stands in the empty prompt, and `Tab` takes it up.
The card is written by a small call to the chat's model, apart from the conversation, after
a turn in which something was run. Turn it off under **Settings**, or with
`next_steps = false` in the [user config](configuration.md#user-config). A model that
runs on your computer writes none, since the chat would wait for it.
