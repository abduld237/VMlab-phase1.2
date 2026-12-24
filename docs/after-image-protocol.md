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

Twelve pairs, each with an order, where the truth is known.

| Pair | What really happened | Right answer |
|---|---|---|
| slid-8 | Pot pushed along its shelf, made from the photo's own pixels | fine |
| slid-7 | White pot pushed along its shelf, made from the photo's own pixels | fine |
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

Needed: all seven bad pairs refused and at least four of the five good ones passed. If not, the
wording of the check is changed and tried again on the same pairs, inside the same limit.

*(Corrected before the first paid call. The first list had P1 and the upside-down magazine F02 as
"fine". Enlarged, neither is: the can lost its wooden handle, and the line under the magazine's title
turned into other letters. P1 moved to the bad pairs, F02 was dropped, F06 and two moves made from
real pixels came in.)*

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
