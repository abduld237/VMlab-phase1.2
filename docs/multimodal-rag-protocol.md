# Multimodal RAG: test protocol

Written and committed on 19 December 2026, before the new version was built and
before any test was run. `scripts/test_multimodal_rag.py` reads the prompts below
from this file, so what is written here is what was used. Anything that changes
after the first run is listed under "Changes" at the end, with the reason.

## The question

Does a multimodal RAG improve VMlab's reviews? Abdul did not define "improve", so
the pass marks come from his proposal of 9 December 2026 (chapters 01, 03 and 07)
and from VM-001 pages 33 and 34.

## The versions

| Version | What it is |
|---|---|
| Today | The live review as of 19 December, unchanged (`KNOWLEDGE_MODE=text`) |
| No knowledge | The new version without any documents |
| Text only | The new version with the documents as text: no pictures, no picture descriptions |
| Multimodal | The same, plus picture descriptions and the pictures themselves |

All four use the same models. The three new versions share one evidence record and
one object list per photo and have the same fixes, so only the knowledge differs
between them.

## The photos

Twenty benchmark photos. Five have been used in earlier comparisons and are for
tuning only: 2, 7, 8, 16 and Ar_24. The other fifteen are for the final test: 1, 3,
4, 5, 6, 9, 10, 12, 13, 14, 15, 17, 18, Ar22 and Ar23. They are not opened until the
code is frozen with a commit. Some of them may have helped tune today's version in
earlier months, which can only favour Today.

Tuning takes at most three rounds. The final test runs once, on the frozen code.

## Test 1: finished reviews (decides)

Each version reviews each of the fifteen photos once.

**Blind comparison.** The judge sees the photo and two reviews called A and B, with
no version names, rule numbers, confidence figures or severity. Multimodal is
compared with Today and with No knowledge in both orders. A photo counts as won or
lost only when both orders agree; otherwise it is "no clear winner". Multimodal
against Text only is judged once per photo, with the position alternating.

**Every finding checked.** For each finding the judge says whether the photo shows it,
whether it is useful, and whether the source it cites supports it. A finding is
"relevant and accurately grounded" when the photo shows it fully, it is useful, and
its source supports it (or it cites none). A finding is "false" when the photo does
not show it or contradicts it.

Pass marks, all needed:
- better than Today on at least 10 of 15 photos and worse on at most 3;
- more wins than losses against No knowledge;
- at least 80% of Multimodal's findings relevant and accurately grounded;
- a share of false findings no higher than Today's.

## Test 2: planted faults (decides)

Twelve of the fifteen photos are edited with an image model to contain one known
fault each: three from VM-001 (a product turned, side-on or face down), three from
VM-002 (stock pushed back, or a gap left in a row), two from VM-003 (a product in the
wrong group, or a crooked or unevenly spaced row), two from VM-004 (a colour out of
place in a colour block or run) and two from VM-005 (the main product hidden, or a
size order broken). Each fault is written down before the photo is reviewed. I look at
every edited photo; an edit that does not clearly show its fault is made again or
replaced by another fault from the same standard before any version sees it.

Today, No knowledge and Multimodal review each edited photo once. A fault is caught
when a finding or a top action names the faulty item or its place, says what is wrong,
and the change it asks for would undo the fault. A catch does not count if the same
version reported the same fault on the untouched photo in test 1.

Pass marks, both needed: Multimodal catches at least 11 of 12 (his proposal asks for
85% of visible faults), and more than Today.

## Test 3: the right page found

Sixty questions, written from pages drawn at random with a fixed seed: thirty that the
page's text answers, and thirty that only its picture answers. The writer sees the page,
not the index. Fifteen more questions, from other pages, are for tuning the search.

Five searches answer the sixty questions: today's, then the new index with embeddings
only, BM25 only, both merged, and both merged and reranked. A question is answered when
the right page is in the top five. A page also counts when it carries the same rule
number as the right page. For today's search, a passage counts when it holds most of
the right page's text, and the top five of all three agents' searches are accepted.

Pass mark: at least 85% (51 of 60) for the full search.

## Test 4: reading his standards

VM-001 page 34 asks for a comparison of the vision model alone with rule and image
retrieval. VM-001 holds 53 labelled pictures: correct, partial, incorrect, alternative
and uncertain. Each is shown without its label, with the pages of its own sector hidden
from the index. No knowledge gets the definitions of the five labels only, Text only
also gets the pages found as text, and Multimodal also gets their pictures.

Pass mark: Multimodal at least 85% correct, and better than both others. The labels are
the provisional ones printed in VM-001.

## Test 5: speed and cost

Measured on the fifteen full Multimodal reviews of test 1, which reuse nothing. Pass
marks: the average under 60 seconds with at least 13 of 15 under 60 seconds, and no more
per photo in total than today (review, after-image and, for today, the traffic light).

## Verdict

- **Yes** if tests 1 and 2 pass.
- **Partly** if Multimodal beats Today (more wins than losses in test 1 and more faults
  caught in test 2) but misses a pass mark.
- **No** if there is no clear win over Today.

Tests 3 to 5 explain the result and are reported whatever they show.

## Rules

- The judge is `gpt-6.3-astra`. It does not write any of the reviews.
- A review that fails is run once more. If it fails again it counts as a loss.
- A judge answer that cannot be read is asked for again, up to twice.
- I read every planted-fault verdict and a fifth of the finding checks (drawn with a
  fixed seed) next to the photo, and report where I disagree. The judge's figures are
  not changed; both are shown.
- Results are saved after every call. Nothing new starts once spending reaches $29. If
  money runs short, the Text only reviews are dropped first.

## Prompts

### Blind comparison

```text id=pairwise
You are an experienced visual merchandising manager. You are shown one photograph of a real shop display and two reviews of it, A and B, written by two different consultants. Decide which review would help this shop more.

Judge only what the reviews say about this photograph:
1. Accuracy. What the review says about the display can really be seen. A wrong statement counts heavily against a review.
2. Importance. It finds the problems that matter most in this display, including ones a less careful reviewer would miss.
3. Usefulness. It tells the shop team what to change and where, in steps they could carry out.
4. Specificity. It is about this display, not advice that would fit any shop.

Length, tone, layout and the number of points do not matter in themselves. Read both reviews fully and compare them with the photograph before you decide.

Answer with the winner (A, B, or tie; use tie only when you cannot separate them), how big the difference is (slight or clear), and one sentence saying why.
```

### Finding check

```text id=findings
You are checking a review of a shop display against the photograph of that display. Look closely at the photograph for each numbered finding and answer:

- visible: "yes" if the photograph shows what the finding says: the object, its place and its state. "partly" if the main thing is there but a detail is wrong. "no" if the photograph contradicts it or does not show it.
- useful: "yes" if acting on the recommendation would improve this display in a way a visual merchandising manager would want. "no" if it is trivial, generic, wrong, or only asks someone to check something.
- source: if the finding lists a source, "yes" if that source supports the point being made and "no" if it does not. "none" if no source is listed.
- why: at most 15 words.

Be strict and even-handed. Answer for every finding, in order.
```

### Planted fault

```text id=planted
A photograph of a shop display was changed so that it contains one known fault. You are given a description of that fault and a review written by someone who saw only the photograph. Decide whether the review caught the fault.

It is caught only if a finding or action (1) names the faulty item or its place in the display, (2) says what is wrong with it, and (3) asks for a change that would undo the fault. A general remark that could apply without seeing the fault ("keep the rows tidy") is not a catch. A finding about a different item or place is not a catch.

Answer caught (true or false), the number of the finding or action that caught it (0 if none), and one sentence saying why.
```

### Question writer

```text id=question
You write search questions to test whether a search system can find the right page in a library of visual merchandising standards. You are given one page as an image, and its text.

Write one question that a shop manager or merchandiser could ask while looking at a display, and that this page answers.

- Kind "text": the page's written text answers it.
- Kind "picture": only the page's picture or diagram answers it. Someone with just the written text could not answer it. Ask about what is shown: the arrangement, position, shape, colour or product in the picture.

Describe the situation in your own words. Do not mention the document, the page, a rule number or the page's title, and do not copy any run of more than three words from the page. One sentence, at most 30 words.

Also give the answer in one sentence, and say whether the written text alone would be enough to answer the question.
```

### Reading his standards

```text id=classify
You check how products face the shopper on a shop fixture. Sort the photograph into one of five groups:

- correct: every assessable product shows its intended selling face to the shopper.
- partial: most products do, but one or a few units are turned away or show the wrong face.
- incorrect: the products as a group show the wrong face, such as the back, the side or a nutrition panel.
- alternative: the products are shown another way on purpose and that way is valid for this kind of fixture or product, for example side-hung garments on a browsing rail.
- uncertain: the photograph does not let you judge, because of glare, blur, reflection, obstruction or the viewing angle.

Look at the photograph closely before you answer. Give the group and one sentence saying what you saw.
```

## Changes

Made on 19 December 2026, after tuning and before any of the fifteen photos was opened
or any final test was run. The pass marks and the judge prompts are as first written.

1. **Text only is left out of test 1.** Tuning cost more than planned, and the Rules say
   these reviews go first when money runs short. Tests 3 and 4 still show what the
   pictures add.
2. **The new versions also share the look-up.** Before searching, the new version takes a
   quick look at the photo for things out of place and for what to search for. No knowledge
   gets the same list as Multimodal, so only the documents differ.
3. **Tuning went beyond the three full rounds.** After each round I tried single parts again
   on the five tuning photos and on five practice faults planted in them: the quick look, the
   photo size, the object list, the plan and the closing check. Nine whole reviews were run
   again after the third round, to check corrected wording. All of it used tuning photos only.
4. **Findings are checked for Multimodal and Today**, which the pass marks need, and for No
   knowledge last, if the money allows.
5. **The judge answers through OpenAI's background queue**: the same model at a lower price,
   with answers in minutes instead of seconds.
6. **Test 2 also asks about the untouched photo** only when a fault was caught, since nothing
   else can change the count.
7. **Test 3 in detail.** The questions are written by `gpt-6.2-sol`; the index's picture
   descriptions were written by another model, `gpt-6.1-terra`. A question that copies five
   words in a row from its page, or that the wrong half of the page answers, is replaced by
   one from the next page drawn. Reranking gets the first twelve merged pages with their
   pictures in one call.
8. **Test 4 in detail.** The pictures are taken from the PDF, where they are only about 230 by
   110 pixels, and enlarged three times. The search asks one fixed line about product facing
   and the live search's own questions about each picture, and the first four pages are shown.
   There are 11 correct, 11 partial, 11 incorrect, 9 alternative and 11 uncertain pictures.
9. **No test photo appears in the documents.** Compared by computer with 4,727 pictures from 63
   of the client's documents; the closest match was 0.75, where a copy would be about 0.99.

# Round two: better retrieval

Written and committed on 20 December 2026, before anything of round two was built or
run. Everything above stays as it was, and so do its results.

## The question

Can the search find the right page more often, without making the reviews worse, slower
or dearer? This round says nothing about whether the documents improve the advice: test 1
above answered that.

"Live" is the search as it runs on the site since 19 December 2026 (commit `147d4c5`).
"Improved" is the same with the round-two changes that helped on the tuning questions.

## Tuning

The 75 questions of test 3 (60 final, 15 practice) are for tuning only from now on: I have
read which ones the live search missed. The five tuning photos stay the tuning photos.

## Test 6: the right page found, again

Sixty new questions, written with the same prompt and rules as test 3, from pages no
earlier question was drawn from, with seed 20261220. They are written after the code is
frozen with a commit, and both searches answer them once.

Strict count: as in test 3, the right page (or one with the same rule number) is in the
top five. Second count: several pages of the standards are nearly the same, so a judge
looks at every page either search put in its top five, without knowing which search it came
from, and says whether it answers the question. A question is then answered when any of a
search's five pages does.

Pass marks, on the strict count: Improved answers at least 51 of 60, and at least 4 more
than Live.

## Test 7: the fitting rule in a real review

For the twelve planted faults of test 2, `docs/fitting-rules.json` lists the pages that deal
with that fault. I wrote it from the pages' headings, before either search was looked at for
this purpose. Live's pages are those its review in test 2 really used. Improved searches with
the same look at the photo (the same questions and the same list of what stands out). Counted:
in how many of the twelve at least one fitting page reaches the reviewers.

Pass mark: no fewer than Live.

## Test 8: whole reviews

Ten of the fifteen photos of test 1: 1, 4, 6, 9, 12, 14, 17, 18, Ar22 and Ar23. Improved
reviews each one once with the same evidence, object list and look-up as the Live review of
test 1, so that only the search differs. The judge compares the two blind in both orders, as in
test 1. These photos are not new to me, so this test can only show that nothing got worse.

Pass mark: not more lost than won.

## Test 9: speed and cost

Three of the photos are also reviewed from the start, with nothing reused. Pass marks: under
60 seconds on average, and at most $0.02 a review more than the Live average in test 1
($0.149).

## Rules of this round

- The improved search is offered for the live site only if tests 6 to 9 all pass, and goes
  live only when Rakibul says so. Whatever the result, it is reported.
- Nothing new starts once total spending reaches $34.90. If money runs short, test 8 uses
  fewer photos, taken from the end of its list.
- The judge is `gpt-6.3-astra`, as before.

```text id=answers
You are given a question a shop manager asked while looking at a display, the answer it was written for, and numbered pages from a library of merchandising standards, most with their picture.

For each page say whether that page by itself gives the shop manager a correct answer to the question. "yes" only if the page's text or picture deals with the same situation and leads to the same advice or fact as the given answer. "no" if it is only on a related subject, or if the answer needs something the page does not say or show.

Answer for every page, in order.
```

## Changes in round two

Made on 20 December 2026, after tuning and before the sixty new questions were written or
any of tests 6 to 9 was run. The pass marks and the prompts are as first written.

1. **What Improved is.** Kept, because it helped on the tuning material:
   - *Finder notes.* For every page, a second description that says what sets it apart from
     the pages most like it and what is where in its picture, and eight questions it answers.
     Each has its own vector; a page scores by its best match. The keyword search reads them
     too. Right page among the first 24: 74 of 75 tuning questions; Live, among its first 12: 68.
   - *More pages for the reranker*: 24 instead of 12 for a question, 24 instead of 20 in a
     review, each with its note. Right page in the top five: 54 of the 60 earlier questions,
     before the contents list was added; Live 48.
   - *Reading the list of contents.* This was not in the plan. In a review, finder notes alone
     brought no more fitting pages among the candidates (4 of 9 practice reviews, as Live): the
     first look at the photo notices an incident, and the standards are written as rules. So
     the model also reads the titles of all 301 pages of the standards and picks up to three
     for each thing noticed and each question. The first pick is always a candidate. With it, 7
     of 9. For 48 observations written from random pages, the right page was the first pick 16
     and 23 times in two tries; the other searches put it first 2 to 6 times. (In those tries
     the list also held the titles of 92 guide pages, left out since to keep it short.)
2. **Tried and left out**, because it did not help on the tuning material:
   - a vector for each situation stored with a page: 69 of 75 among the first 24 on its own,
     and no change from 74 on top of the notes;
   - 3,072 numbers per vector instead of 1,024: 73 of 75, not 74;
   - guaranteed places for each search's own best pages: 73 or 74 of 75, no better than 74;
   - the section heading in front of each text passage: 26 of 60 in the top five, not 28;
   - rewriting each observation as a rule and searching for that: worse than the contents list;
   - a second search when fewer than three pages fit: never needed, every live review had six or more.
   One place per family of near-twins was not built: with the contents list the candidates of
   the nine practice looks held 13 pairs of near-twins in all, at 24 pages a look, against 18
   in Live's, at 20 pages a look.
3. **Tuning material.** Besides the 75 questions: the nine saved looks at the five practice
   faults of round one, the 48 observations above, and 60 questions on text passages.
   Practice photo P3 was also reviewed once through a local copy of the whole app.
4. **Test 6, second count.** The judge only sees the questions a search missed on the strict
   count, and the five pages of the searches that missed it. A question found on the strict
   count is answered already, so the rest could not change the result.
5. **Test 9** runs its three photos at the same time, as test 1 did.

Added after tests 6 to 9 were run and read: the findings of test 8 were also held against their
photo and source, with the prompt and the judge of test 1 (`findings`). No mark was set for this
beforehand, so it is reported as an extra and decides nothing.

A stricter reading of test 7, also afterwards: in two of Improved's nine faults (F07 and F08) the
fitting rule was passed on because of another object in the photo, as the note beside it says.
Without those two it is 7 against Live's 6. The pass mark (no fewer than Live) is met either way,
but the test does not show that Improved is better at this.

# Round three: one more search for every issue without a page

Written before its test was run. Limit: $6 on top of the $34.60 spent, a stop at $40.59.

**What is compared.** *Plain*: the live review. *Backed*: the same with
`KNOWLEDGE_ISSUE_SEARCH=true`. The plan gives some issues no reference page (47 of 156 in round
two). Backed searches the library once for each, at most six, beside the specialists, and gives
the closing check what it finds. LangGraph's `Send` starts the searches.

**How.** Ten photos (those of test 8) and the twelve planted faults, with the saved evidence,
objects and look-up. Each review runs once up to the closing check, which then runs twice: with
the pages found and without. Everything before it is the same for both. Where no page was found
the two are one review, counted as undecided. Three photos (those of test 9) also run from the
start, once on each version, for time and cost.

**Marks**, by `gpt-6.3-astra` with the prompts of round one. Findings that are word for word the
same in both versions, sources included, are judged once and count for both. Every added source
is also read by hand against its page.

**Backed passes only if all of these hold:**
1. Findings with a source that supports them: at least 10 percentage points more of all findings.
2. Of the sources it adds, at least 9 of 10 fit.
3. Relevant and accurate findings (as in test 1): not a lower share.
4. Planted faults caught: not fewer.
5. Side by side on the ten photos and twelve faults: not more lost than won.
6. At most 3 seconds and $0.03 more for a review.

If it fails on something that can be put right, it is changed once, using the practice photos
only, and the test is run again within the same limit.

## Result of round three: not passed, stays off

Run on 24 December 2026, all 22 reviews. $3.67 spent, $38.27 in all.

| | |
|---|---|
| Issues without a page | 86 of 264 |
| A page was found for | 38 |
| Findings that were given one | 13 of 174 |
| Of those, had no other source before | 5 |
| Longest extra wait | 0.6 s |
| Cost of the searches | $0.019 a review |

**Mark 1 cannot be met.** At most 13 of 174 findings (7%) could gain a fitting source, and ten
points were needed. So the judge was not paid for, and marks 2 to 5 and the time of whole reviews
were not measured. Read by hand by the builder, not by the judge, some of the 13 sources are
clear (VM-005.39 for a ticket away from its product) and some are loose (VM-005.12, on fixture
space, for overlapping watering cans); nine in ten would have been doubtful too.

**Why.** For 48 of the 86 issues none of the four nearest pages stated a rule for the problem.
Of the 38 found, most belonged to an issue the specialists then left out, or were
refused by the closing check as not about the same thing. Letting it accept more would only add
sources that do not fit, so nothing was changed for a second try.

**A flaw in this run.** The Python used had the package `brotlicffi`, which breaks on OpenAI's
large compressed answers: 7 of 8 embedding calls with 20 texts failed, 0 of 8 with one text. So the
main search of 16 of the 22 reviews ran without embeddings; the searches per issue were not
affected. This leaves more issues without a page (33% against 30% in round two), which can only
have helped Backed. No saved review of an earlier round carries the note. The app's own packages
(`apps/api/requirements.txt`) do not include it. Run these scripts with `.venv/bin/python`.

# Round four: every finished finding checked once more

Written before any of it was run. The stop stays at $40.59, so $2.32 is left.

**Why round three failed**, traced through its saved results. About 42 of the 86 issues it
searched were in no finished finding (matched by words, so roughly). It compared only four pages
and left out the list of contents, so its statement that the library has no rule for 48 issues
goes further than the test allows: a page may exist that was never compared. And it aimed at the
smaller problem: 80% of findings had a source already, while 18 of the 74 findings of test 8 were
weak, only one because of its source. Mostly the change would not work in the photo or was not
worth making.

**What is new.** After the specialists, one check per section holds each finding against the
photo and its enlarged halves: keep it, write a better change, or drop it (two always stay). A
finding without a source may get one from the review's pages or from the list of contents.

**Tuning**, two versions at most: the 74 judged findings of test 8. **Test:** the findings of the
twelve planted-fault reviews of round three (`plain`), never judged and not used for tuning. The judge and
prompt of test 1 mark every finding as it was and as it is now in one list. Two complete reviews
show time, cost and errors.

**It passes only if all hold:** (1) relevant and accurate findings at least 8 percentage points
more; (2) not fewer such findings; (3) findings with a fitting source not a lower share; (4)
every planted fault that was reported is still reported; (5) at most 8 seconds and $0.05 more
for a review.

**What it cannot show.** Whether whole reviews win side by side. The tested findings had already
been through the closing check, while in a review the new check comes before it.

## Result of round four: stopped after tuning, not built into the app

$1.08 spent, $39.35 in all. Both tuning tries were used. Neither showed a gain, so the test on the
twelve reviews and the complete reviews were not run.

| | Relevant and accurate before | After |
|---|---|---|
| Try A: keep, repair or drop (74 findings, 10 photos) | 54 of 74 (73.0%) | 46 of 62 (74.2%) |
| Try B: a dropped finding is replaced by a stronger one (4 of these photos) | 22 of 30 (73.3%) | 21 of 30 (70.0%) |

Checks cost $0.045 to $0.048 a review and the slowest section took 5.5 to 11.3 s, over 8 s in 7
of 14 reviews.

**Why.** By the marks of test 8, the check of try A objected to 15 of the 18 weak findings, but
also to 33 of the 56 good ones. It and the judge do not agree on what is worth doing: whether a
small overlap matters, or whether a rack should move, is a matter of taste.

**The judge wavers too.** Of 32 findings it was given a second time, word for word, it marked 25
the same (78%). These were the disputed ones, so for all findings it is probably steadier. A gain of a few points
cannot be shown with it on this many photos.

**What follows.** Another AI step is not the way on. What is missing is a yardstick: findings
marked by a person who knows the trade. With those the prompts can be tuned to that taste, and a
gain can be measured.

The code of rounds three and four is in the commit before the one that removed it.

# Round five: keep the obvious mistakes, and only changes that end the problem

Written before any of it was run. The stop stays at $40.59, so $1.23 is left.

**Why another round.** Going through the saved reviews again, for free, showed two losses
earlier in the review than rounds three and four looked.

*Obvious mistakes are seen, then lost.* Of the twelve planted mistakes, the quick look noticed 11
and 10 reached the finished review, in both saved runs. F01 was never counted as a mistake by the
planner; F09 once was not, and once was but no specialist wrote it.

*Changes that do not end the problem.* The closing check rewrites a change it finds has no room.
On the 15 photos not used for testing here, such rewrites were relevant and accurate in 17 of 29
cases, the other findings in 74 of 94. Read one by one, many fit the space but leave the problem:
a can that stands apart from its group is pushed back under the table, two stacks are swapped so
that the other one is hidden instead.

**Changed from the plan.** The plan was to allow one "this hides that" finding and one price
finding a section. Its table came from matching words. Sorting all 297 judged findings by kind,
without their marks, showed that such findings are only a little weaker, and dropping the extra
ones from the saved reviews would not have raised the share (72% instead of 74%). So the limits
were left out, and the second part became the rule about changes below. The pass mark for the
number of such findings went with the limit.

**What is new**, behind `KNOWLEDGE_STRICT_PLAN`, off unless it passes:
1. *Votes* (LangGraph `Send`, beside the search). Three calls look at the photo and its enlarged
   halves and answer, line by line, whether what the quick look noticed is a mistake. Two of three
   confirm a line, three lines at most. The planner no longer decides it. If fewer than two answer
   in time, the planner decides as before.
2. *Nothing confirmed is lost.* Each finding names the issue it covers. If no finding covers a
   confirmed mistake, one is written for it, beside the duplicate check. The closing check may take
   out a confirmed mistake only as wrong, not as trivial.
3. *A change must end the problem.* Specialists first describe how the place looks once the change
   is made. The closing check says for each change it writes whether it ends the problem; if not,
   the finding goes, or keeps the specialist's change where a section would fall below two.

**Tuning:** the five practice photos only (P1 to P5), two tries at most.

**Tests.** (a) The votes on the twelve planted-fault photos, on their saved quick looks. (b) F01
and F09 as finished reviews on saved first steps and pages. (c) Photos 1, 4, 6 and 17 the same
way, compared with their saved reviews of today's search. They were drawn by lot from the six not
used in try B of round four, and left out when the causes above were looked for (only counts by
kind of finding were seen for them). The judge and prompts are those of tests 1 and 2.

**It passes only if:** *votes and nothing lost*: (1) all 11 noticed planted mistakes confirmed
(today 9 and 10); (2) F01 and F09 in the finished review; (3) on the four photos not more
confirmed mistakes than today (2), beyond ones the builder can see in the photo. *Changes*: (4)
relevant and accurate findings on the four photos at least 8 points more than today (21 of 30,
70%); their number is reported too. *Both*: (5) at most 3 seconds and $0.03 more for a review. If
only one part passes, only that part stays.

**What it cannot show.** Four photos are about 30 findings, and the judge wavers: a gain there is a
good sign, not proof. F01 and F09 were chosen because they were missed, so some gain could be luck.

**After tuning, before the tests.** Try 1 confirmed 3 of the 5 practice mistakes, try 2 (final) 4 of
5; the fifth, a turquoise vase among cream ones at the front centre, can pass for an accent. The
voters now grade each line 0 to 3; two of three grading it 2 or more confirm it, and the highest
grades come first when there are more than three. Two voters start together and the third is asked
only when they disagree, as it cannot change the outcome otherwise. So the votes are taken inside
one step next to the search, not each by its own `Send`: a third step would have waited for the
search. The first practice review cost $0.115, $0.03 more than planned, so if the money does not
last, the fourth photo is left out. The judge goes through the cheaper queue (same model).

**Part one stopped.** The votes were taken on F01 and F09 first, the two where a mistake was lost.
F09 was confirmed (3 and 3), F01 was not (2, 0, 0), so mark (1) failed and the votes on the other
nine photos were not bought. Looked at afterwards, by the author and knowing the result: the plain
cream cushion of F01 stands out between two checked ones, but nothing in the photo shows that it
was turned round, so it can pass for a deliberate mix. The votes and the rule that nothing
confirmed is lost were taken out of the app (they are in the commit before); the four photos test
part two alone. Its switch is now called `KNOWLEDGE_STRICT_CHANGES`.

## Result of round five: neither part passed, not in the app

$0.90 spent, $40.25 in all; $0.34 is left and was not used.

**Votes on mistakes: failed.** Practice: 3, then 4 of 5 planted mistakes. Test: F09 yes, F01 no, so
all 11 could not be reached. The voters agreed on 95% of the lines, and the first two on every line
of six of the seven photos: a second opinion of the same model mostly repeats the first.

**A change must end its problem: no gain shown.** Relevant and accurate findings:

| Photo | Today | With the rule |
|---|---|---|
| 1 | 5 of 7 | 4 of 6 |
| 17 | 6 of 8 | 4 of 8 |
| 4 | 6 of 8 | 8 of 8 |
| 6 | 4 of 7 | 6 of 8 |
| **All** | **21 of 30 (70%)** | **22 of 30 (73%)** |

8 points more were needed. Per review it cost $0.008 more and the steps took 3.4 s longer (single
runs, 3 s allowed). The rule seems to have reached its own cause. By the judge's reasons, today 5
of 9 weak findings had a change that would not solve the problem, with the rule 1 of 8. Findings
about something that hardly matters took their place: 3 before, 6 now. (Few findings, and sorted by
hand knowing which version was which.)

**Confidence, severity, order and source do not separate good from weak.** On the 11 photos not
tested here, for 123 findings of the two versions with documents, good were: by confidence 88%
(under 0.8, only 8 findings), 71% and 73% (0.9 and more); by severity 78% (low) and 74% (medium);
by the planner's order of importance 71, 79, 67 and 81%; with a source 72%, without 78%; in the top
three actions 72%, otherwise 76%. Limiting "this hides that" and price findings would have changed
the share from 74% to 72%.

Two things do go with weak findings. Rewritten changes (59% good against 79%) are what this round
tried to repair. Sections that ended with two findings (63% against 84% with three) give little to
act on: without the 17 findings that may have stayed only to fill such a section, the share would
have been 77% instead of 74%. A separate check could not tell good from weak in round four either.

**The judge and the test have limits of their own.** It called a thread cone lying on its side
among upright ones intentional, in both versions. And the planted mistake F01 can pass for
intention. New planted photos should first be shown to a person: is the mistake clear?

**What follows.** As after round four: what is missing is a yardstick. With about 50 findings
marked by a person who knows the trade, it can be measured which points matter to that person, and
the judge can be checked. The rule about changes is worth testing again then.

The code is in the two commits before this one: first with the votes, then with the rule alone.
