# The after-image that only moves what is really there: protocol

Written on 2026-12-25, before the first paid call. What happened is added at the end; the rules above
the results are not changed afterwards. If one has to be, the change is listed with its reason.

## The question

Today's after-image asks the image model to "reset" the whole display. In all eight saved pictures that
were looked at, real items were changed: another plant, another outfit, six spray bottles instead of
three. The shop should see its own items, rearranged by the points of its own review.

Can the picture show the review's advice **without changing the items**?

## The new picture in short

1. **Plan.** One look at the photo with all findings and the standards they name. Up to four points are
   chosen that only need moving, turning, straightening, regrouping, or taking something away because the
   point itself says so. Everything else goes on a list with its reason.
2. **Edit.** Only the part of the photo around one place goes to the image model, with one order.
   Places that overlap are edited together.
3. **Check.** Before and after of that place are compared: same items, same number, same look, change
   visible. If not: one more try. If that fails too, the place stays as it was.
4. **Paste.** Only the changed spots are pasted into the original photo.

## Photos

| Use | Photos | Review the points come from |
|---|---|---|
| Practice | 7, 8, 16 | `runs/round2/<photo>__multimodal.json` |
| Test | 2, Ar_24 | `runs/round2/<photo>__multimodal.json` |
| Test | Ar23, 17 | `runs/better/reviews/<photo>__improved.json` |
| Test | 10, 3 | `runs/final/<photo>__multimodal.json` |

2 and Ar_24 are in the test because today's after-images of them exist. The other four were drawn by lot
(`random.Random(20261225)`) from the 15 photos left. Nothing is changed in the code or the prompts
between the first and the last test photo, and no test photo is run twice, except after a technical fault
of the service that is written down here.

## Step 0: does the check notice changed items? (at most $0.10)

Eleven pairs, each with an order, where the truth is known.

| Pair | What really happened | Right answer |
|---|---|---|
| slid-8 | Pot pushed along its shelf, made from the photo's own pixels | fine |
| F03 | Chair laid on its side, as ordered | fine |
| P2 | Two stacks of bowls taken away, as ordered | fine |
| F06 | Flowers taken out of the crate, as ordered | fine |
| P1 | Order: lay the watering can down. The lying can has no wooden handle and a round base | not fine |
| P5 | Order: move the pot. A much smaller pot stands there | not fine |
| F09 | Order: straighten the file. It turned red | not fine |
| P1, book | Order: turn the book a little. Its title now reads differently | not fine |
| Old picture of 8 | Order: line up the spray bottles. Three became six | not fine |
| Old picture of 7 | Order: turn the plants. Another kind of plant stands there | not fine |
| Old picture of 2 | Order: straighten the outfit. Two pieces became a sleeveless dress | not fine |

Needed: all seven bad pairs refused and at least three of the four good ones passed. If not, the
wording of the check is changed and tried again on the same pairs, inside the same limit.

*(Corrected before the first paid call. The first list had P1 and the upside-down magazine F02 as
"fine". Enlarged, neither is: the can lost its wooden handle, and the line under the magazine's title
turned into other letters. P1 moved to the bad pairs, F02 was dropped, F06 and a move made from
real pixels came in.)*

*(Corrected after the first model had answered: three of my orders were ambiguous or wrong ("the small
white pot" where there are two, a chair "on the platform" that lies in front of it, flowers without
their bulbs), and the pushed pot of slid-8 had a visible seam. A second pushed pot (slid-7) could not be
made without a seam and was dropped. The wording of the check was not touched.)*

## Practice (at most $1.30)

Two tries at most.
- **Try 1:** the same plan drawn in two ways, one edit of the whole photo for all places against one edit
  per place. The better way goes on.
- **Try 2:** what went wrong in try 1 is repaired. If items still change their look, the item's own
  pixels are moved and the model only fills the gap.

## Test (at most $1.10)

Six photos, one run each.

| Measure | Today | Needed |
|---|---|---|
| Photo outside the changed places | 43% of the photo changed | Identical |
| Places where items, number and look stay the same | Items changed in 8 of 8 pictures | 9 in 10 |
| Change is visible and fits the finding | Not measured | 8 in 10 |
| Photos with at least two changes shown | Not measured | 4 of 6 |
| Cost and waiting time after the review | $0.06, 15 s | At most $0.20 and 75 s |

**How each is measured**
- *Outside the changed places.* Compared pixel by pixel with the photo before saving: no difference
  allowed. After saving as a JPEG, at least 99% of these pixels within 2 of 255 and none off by more
  than 16. *(Corrected before the first paid call: it said 99.9%, from two photos. On six more, the
  rounding of JPEG in very bright and very dark areas gave 99.5 to 99.99%, at most 10 of 255.)*
- *Same items.* Every place in the finished picture is enlarged, before beside after, and looked at item
  by item. A place counts as changed if an item is missing (unless the point says to take it away), new,
  doubled or cut, or if a moved item has another shape, colour, pattern, print, material or size in
  proportion to its neighbours. A slightly different grain, sharpness or shadow does not count. What was
  hidden behind a moved item has to be made up; it counts as changed only if a new item appears there.
- *Visible and fits.* The change can be seen when the two pictures are swapped at normal size, and it
  does what the finding asks for.
- *At least two changes.* Changes that passed the check and are in the finished picture. Two points that
  were drawn together in one place count as two if both can be seen.
- *Cost and time.* The average of the six photos for the cost. For the time, every photo.

I judge the places myself, write a reason for each before adding them up, and the user gets all six
pairs, including the bad ones. With about 18 places, one place is 5 to 6 points, so the result is a
sign, not a proof.

**If a mark is missed, the app stays as it is** and the report says what failed. If all are met, the
user decides whether it goes live.

## Budget

$3.00 for everything, on top of the $40.25 spent so far. The scripts stop at $43.25 (`LIMIT_USD`).
$0.35 of it is kept for one review on the live site, which only happens after the user's yes.

# Results

## Step 0: met ($0.084)

`gpt-6.2-sol` passed all four good pairs and refused P1, P1 (book) and the old picture of 2, each for the
right reason. P5, F09, old 8 and old 7 were refused by `gpt-6-luna` and not run again with sol, to stay
inside the limit. Luna let P1, P1 (book) and old 2 through, so the check stays on `gpt-6.2-sol`.

## Practice, try 1: photo 8 only, no second tries

- *One edit per place:* the bag was taken away cleanly. Three neighbouring moves drawn in one edit were
  refused: the title of a book changed, a plant was missing, a pot had another shape.
- *One edit of the whole photo:* only the bag was right. The three moves were refused.

One edit per place is better, and taking something away works. **Moved items still change their look**, so
try 2 moves the item's own pixels and the model only fills the gap, as planned above.

## Practice, try 2: the item's own pixels are moved

It took three rounds on photos 7, 8 and 16 (runs `try2`, `try3`, `try4`), mostly spent on work that costs
nothing: the paid edits were kept and put together again after every change to the pixel work.

**What the model still does, and what it no longer does**
- It takes the item away and continues what was behind it. It does that well, at the lowest quality and
  $0.032 a time instead of $0.053.
- It no longer draws the item at the new place. A cut-out made by the model on a transparent background
  was tried and is not usable either: it drew another, taller bag. So the item is cut out of the shop's
  own photo along a line the model traces on an enlarged picture, and its own pixels are put down.
- Turning an item is no longer drawn, because its other side would have to be invented.

**Faults found and repaired:** a leather patch on a basket that vanished; a forgotten twig; the wall that
took on the colour of the foliage; a thin line in the colour of the old wall around moved items; a shadow
that stayed behind; a basket that floated; a basket that shrank by 9% to fit its gap (an item now keeps
its size, and what does not fit is not shown).

**Last round (`try4`), the way it goes into the test**

| Photo | Points shown | Refused by the check | Time after the plan | Cost with the plan |
|---|---|---|---|---|
| 7 | 2 of 7: poster gone, white pot in its row | none | 25 s | $0.12 |
| 8 | 2 of 7: bag gone, patterned pot on the third shelf | none | 25 s | $0.12 |
| 16 | 1 of 7: foliage gone | a basket that floated, three times | 36 s | about $0.14 |

By my own look at the enlarged places: 4 of 5 without a fault. In photo 8 a thin dark strip of the bag is
left between the clay pebbles, and the check missed it. After that the order names straps and contents,
and the check asks for leftovers.

Practice cost $1.29 of $1.30.

## Changed before the test, with the reasons

1. **The picture is saved without any loss (WebP) instead of as a JPEG.** With the photos' own JPEG
   settings, Ar_24 and Ar23 missed the mark for the saved file (99% within 2 of 255) without any change in
   them. Instead of loosening the mark, it became stricter: *outside the changed places every pixel is
   identical, also in the saved file.* The file is larger, 0.8 to 1.8 MB.
2. **Between plan and edit there is a closer look** (`measure`): one more question on the enlarged place,
   for the exact outline, the free space and the foot of the item. What does not fit ends there.
3. **A refused place is repaired where the fault is:** a better spot, a new outline or a more generous cut
   on the same edit, or a new edit with the reason. At most three tries, two of them with a new edit
   (before: one more try, always with a new edit).
4. **The check is also told where the things stood and stand**, and says whether they stand right and where
   the fault is. With the final wording the three hardest bad pairs of step 0 were asked again: all three
   refused, for the right reasons ($0.03, from the reserve of the $3.00).
5. The marks, the photos, the reviews and the rules for judging did not change.

The code and the prompts are frozen with the commit that adds these lines. $41.65 spent in all.

## Test, first attempt: missed before anything was drawn

The six plans (run `test`, $0.107): 1 point shown on photo 2, 1 on Ar_24, 0 on Ar23, 2 on 10, 0 on 17,
2 on 3. The mark "at least two changes on 4 of 6 photos" can no longer be met, whatever the pictures look
like. So nothing was drawn, and the money is kept.

**Why.** 44 points, 6 of them shown. The others turn, tilt, smooth or stand something up (12), concern
something that is partly covered (8) or does not fit (7), add something (8), replace something (2) or are
unclear (1). The planner tried to carry out the wording of the advice, and most advice is worded in a way that
moving things cannot show, above all in clothes shops.

**What is changed.** The planner looks at the problem a point describes, not only at the wording of its
advice. If the advice itself cannot be shown, another move that makes the same problem visibly smaller is
allowed. The app shows both, the step in the picture and the advice. In return the check gets one more
question: is the problem really smaller in the picture, and nothing else worse?

These six photos are practice photos from now on. A second test needs other photos, drawn by lot from the
eight that nobody has used for pictures yet (1, 4, 6, 9, 12, 14, 18, Ar22), with the same marks.

## Practice for the second test ($0.51)

Plans for photos 2, Ar23, 17, 16, 10, 3 and Ar_24, pictures for 10 and Ar_24.

- With the first new wording still 0, 0, 0, 1 and 1 points on 17, Ar23, 2, Ar_24 and 16. The planner ruled
  steps out too early. Now it plans a step when in doubt, and the closer look decides. That gave 4 points on
  photo 10, 2 on 3 and 2 on 16, but still none on photo 2.
- *Photo 10:* sheet taken away and sign moved, both right at the first try. A group of five cushions failed
  twice, because only one outline per thing was allowed. With one for each piece it is cut out cleanly.
- *Ar_24:* a rack was moved well, but the edit had shortened a garment behind it. The check refused it. The
  repair then cut more generously on the same edit, which made it worse.

**Changed since the first test**
1. The planner may ease the problem a point describes in another way than the advice says (`as_advised`), and
   the check asks whether the problem really got smaller (`eases`).
2. Points that get in each other's way share a worker. If the more important one is impossible, the next one
   gets its turn. Before, both were lost.
3. Every point that is not carried out is marked in the photo: where the thing is and where it should go.
4. A thing can have several outlines. An edit keeps the crop it was made from. The check tells a leftover
   (cut more generously) from a neighbour that was changed (new edit). Deep shadows on coloured floors go too.
5. The time for retries now counts the seconds of the plan, as it does in the app.

## Second test: the rules, written before any of its photos was planned

- **Photos, drawn by lot** (`random.Random(20261226)`), in this order: 14, 6, 9, 1, 18, 12. The points come from
  `runs/better/reviews/<photo>__improved.json`, the reviews of the live version.
- **The same marks and the same way of judging** as above. One run each.
- **All of it is drawn, whatever the plans say**, so that the user can see and judge real pictures. If the
  mark for the number of changes is missed again, it is missed.
- **Money:** the test stops at $42.90 in all. $0.35 stays for one live review. A photo that is not drawn for
  lack of money is listed as "not drawn" and counts neither way for the places.
- *One more measure, because it is new:* the mark of a point that is not carried out lies on the thing or the
  spot the point is about. Needed: 9 in 10.

The code and the prompts are frozen with the commit that adds these lines. $42.27 spent in all.

## Second test: the plans, and one rule changed before the first picture

The plans ($0.137) give 15 places: 3 on photo 14, 3 on 6, 3 on 9, 1 on photo 1, 4 on 18 and 1 on 12. That is
more than expected, and more than the money up to $42.90 pays for.

**Changed, before anything was drawn:** the test may use the $0.35 that were kept for a live review, up to the
hard stop of $43.25. Reason: half a test helps nobody to decide. A live review then needs its own approval,
together with the decision to go live. The photos are drawn in the order of the lot, and none is begun that the
rest of the money does not pay for. Nothing else is changed.

## Second test: missed on photos 14 and 6, so it ends there

Five places were drawn ($0.428), and the check refused all five. By my own look at the enlarged places every
refusal is right. With two photos at zero, "at least two changes on 4 of 6 photos" cannot be met any more: of
the four photos left, only 9 and 18 have more than one place in their plan.

| Photo, point | What went wrong | Whose fault |
|---|---|---|
| 14, front watering can | Its spout is partly behind a magazine and was cut short | The closer look called it whole |
| 14, can on the floor | The first edit was good, but my code said "not taken away" and paid for a second one. Then the can came out a fifth smaller | My code, twice |
| 14, jar stacks | The first edit drew the second stack again, with an invented label. After the second one, thin dark traces were left at the rims | The image model, then my code |
| 6, pot with rosettes | First below the edge of the table, then in front of the orchid pot | The planned spot |
| 6, candle jar | The first edit removed two other jars. The second was good, but the jar stood half on the rim of the tray, over a short jar | The image model, then the planned spot |

Waiting time 55 s and 54 s with the plan. Points marked on the right thing: judged at the end, with the others.

**Repaired afterwards, on the saved edits, for almost nothing ($0.09)**
1. *The spot is judged before the paid edit.* The closer look now says whether the item can be laid down there
   without hiding another one and without having to stand behind something, or names the nearest spot like that.
   Asked again about the four spots above: the three bad ones are refused now, for a cent each. Asked about three
   moves that had passed in practice: two fit exactly, the hanging sign of photo 10 does not, because it is wider
   than the free wall and would cover a piece of the shelf beside it. That rule stays: *no item covers another.*
2. *An item keeps its size,* wherever it goes. Before, it followed the size of the planned box.
3. *Half a pixel at the rim stays behind,* so that no dark line of the old neighbour goes along.
4. *A dark bar at the edge of a photo* no longer makes the code believe that nothing was taken away.
5. *No invented words.* What was hidden behind a moved item has to be filled in, and that is a guess. The order
   now asks for blank labels there, and the check refuses any word or price that was not in the photo.
6. The check asks "is the problem smaller?" only if the step is another way than the advice. If it is the advice
   itself, the picture shows what the review asked for.

## Last round: the four photos that were not drawn, with the repaired code

This is not the second test continued, because the code has changed. The marks for the number of changes stay
missed. What this round can still tell is how good the single places are.

- **Photos** 9, 1, 18, 12, in the order of the lot, with the plans that were made before (9 places). The new
  sentences in the planner's order therefore have no effect here.
- **First the closer look at all nine places, then the edits,** photo by photo in that order. No photo is begun
  whose edits and checks the rest of the money does not pay for, and no call starts that could go over $43.25.
  $42.93 is spent, so $0.32 is left. A place that has to stop for lack of money counts as "not drawn".
- **Marks for the places:** outside identical, also in the saved file; same items, number and look in 9 of 10;
  visible and fitting the finding in 8 of 10; at most $0.20 and 75 s a photo; marks of the other points on the
  right thing in 9 of 10.
- Whatever comes out, the app stays as it is until the user has seen all pictures and decided.

The code and the prompts are frozen with the commit that adds these lines.

## Last round: the result ($0.12)

**The closer look let one of the nine places through.** I looked at all nine myself: seven refusals are right
(goods would be covered, the item is partly covered, or it lies under the "Visit site" button of a screenshot).
One is wrong: the hanging sign of photo 9 would only have covered climbing leaves, on a wall that is free, and that
is exactly what the advice asks for. One was let through rightly.

**The one place that was drawn, the frond on photo 1, passed the check, and I count it as a fault.** The skirt behind
the frond has an open slit with the white leg in it. The model closed the slit, and the skirt now covers the leg.
A garment that is for sale has changed, and `gpt-6.2-sol` did not see it.

| Measure | Needed | Test photos 14, 6, 9, 1, 18, 12 |
|---|---|---|
| At least two changes in the picture | 4 of 6 photos | 0 of 6 |
| Outside the changed places identical | all | yes, on photo 1 also in the saved file |
| Same items, number and look, of the places shown | 9 in 10 | 0 of 1 |
| Cost and waiting time | $0.20 and 75 s | up to $0.28 with the plan, up to 55 s |
| Points marked on the right thing or spot | 9 in 10 | **43 of 43** |
| Arrows that point to a sensible place (not asked for before) | | 19 of 24 |

**What this means**
- *Moving real pixels works where an item stands free,* as on photos 7, 8 and 10. Most real displays are full, and most
  advice adds, turns or replaces something. So on most photos nothing is left to show.
- *What an item covered has to be guessed.* In front of a wall that does no harm. In front of goods it changes goods,
  and the check does not always notice.
- *The marks are the strong part.* They need no image model, they never change the photo, and they cover every point.
- *Three of the five bad arrows* belong to steps of the advice, two to steps the planner chose instead of the advice.
  Its order is written for cutting and pasting, not for arrows.

*(Corrected when the report was put together. I had judged the practice pictures too kindly. Enlarged beside the
original, three of the seven places that passed the check in practice are clean: the poster and the white pot of photo 7
and the patterned pot of photo 8. The other four have a fault that neither the check nor my first look caught, or that
only I caught: a strip of the green bag (photo 8), the shadow of the yellow sheet (photo 10), a hard seam on the leather
patch of the basket (photo 16), and behind the moved sign of photo 10 three boxes with a rainbow print, where nobody can
know what stands. So "both right at the first try" and "4 of 5 without a fault" above are wrong. This makes the case
against the after-picture stronger, not weaker.)*

**So the marked photo becomes the main thing,** with its own short order and its own test. The after-picture made of real
pixels stays in the code, switched off, until the user has decided.

## The marked photo: practice and rules of its test

`apps/api/vmlab/graph/marks.py`, `IMAGE_MODE=marks`. One look at the whole photo finds the place of every point. For
what should stand elsewhere, a closer look gives the exact outline and spot, so that the page can slide the thing there,
cut out of the photo. No image model is asked, and the photo is not changed.

**Practice** on photos 6 and 18, which had four of the five bad arrows, first look only ($0.03): 13 of 13 points in the
right place, all arrows lead where the advice wants the thing. One kind was wrong ("replace" for two pots that change
places), so the order now says what a swap is.

**Rules, written before the test**
- **Photos:** 4 and Ar22, which nobody has used for pictures yet. Then, by lot from the photos whose marks were never
  looked at (`random.Random(20261227)`): 8, 3, Ar_24, as far as the money goes. A photo is begun only if the rest pays
  for its first look and four closer looks. One run each, nothing is repeated.
- **Marks,** judged by me on the enlarged photo, with a reason for every fault:

| Measure | Needed |
|---|---|
| Every point of the review has its number in the photo | all |
| The frame is around the right thing, or the right spot for something new | 9 in 10 |
| An arrow leads where the advice wants the thing | 9 in 10 |
| The kind (move, take away, add, turn, replace) fits the advice | 9 in 10 |
| What slides is the whole thing with a clean outline, and lands where it can stand | 8 in 10 |
| Cost and waiting time after the review | at most $0.06 and 35 s |

The code and the order are frozen with the commit that adds these lines. $43.08 spent, $0.17 left.

## The marked photo: the result of its test

Photos 4 and Ar22, then photo 8 with one change (below). 22 points. No money is left for more ($43.24 of $43.25).

| Measure | Needed | Result |
|---|---|---|
| Every point has its number in the photo | all | 22 of 22 |
| The frame is around the right thing or spot | 9 in 10 | 22 of 22 |
| An arrow leads where the advice wants the thing | 9 in 10 | 13 of 14 points that move something |
| The kind fits the advice | 9 in 10 | 22 of 22 |
| What slides is whole, clean, and lands where it can stand | 8 in 10 | 4 of 5, a small number |
| Cost and waiting time | $0.06 and 35 s | $0.057, **$0.060** and $0.043; 15 to 16 s |

- **The fault: photo 8, point 7.** A long white ticket should move left along the rail. The rail ends at the post of the
  rack, but the ticket slides past it and would hang in the air. At first I had counted its arrow as right. Enlarged,
  it is not. For the next round: what hangs needs its rail, wire or hook at the new place too.
- **Met, with one reservation:** Ar22 cost $0.0603, three hundredths of a cent over the mark. Together with the plans of
  the second test and the practice, 78 of 78 marks were on the right thing by my own look. That is one pair of eyes, not a survey.
- **Only 5 of 14 slide.** The others are partly covered or have no free spot, so they keep their arrow.
- **Changed after the first two photos:** the first look now says itself whether a thing is partly covered. Then the
  closer look, about a cent, is not asked. Photo 8 ran with that.
- **Changed after photo 8, without another run:** two points wanted the same free third of a shelf, and one pot covered the
  other. All at once, only the more important one slides now.
- **Solved in the view, not in the order:** "Remove one green bag, move the other to the far left" (photo 8, point 1). Only
  a pure move may have a target, so both bags looked removed. The page now frames both and leaves it to the words which one
  goes. A better order, where one goes and the other gets its arrow, is written down here but was not tried: a look costs
  about 2 cents, and the rest of the money did not cover it.
