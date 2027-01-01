# Movement codebook, version 1.0

This is the coding manual for the movement events on the "Analyze video" page. It follows the project's *Multimodal Behavioural Analysis Framework*.

**Status:** a proposed research coding standard informed by Labanotation and Laban Movement Analysis (LMA). It is not an official Laban scoring standard. The number limits below are pilot values set by eye on two clips, and need checking against trained coders.

## Rules that always apply

1. Write down what is visible before saying what it might mean.
2. Give the context: what was being said, to whom, and in what setting.
3. Give at least one other explanation for every possible function.
4. Never code feelings, lying, intentions, hostility, trustworthiness or agreement. Movement does not show them.
5. Something you cannot see is missing. It is not "still" and it is not zero.
6. Use NA when unsure. A forced code is worse than NA.
7. Never add up Effort ratings, and never make one overall score.

## Who decides what

| Decided by the computer (a proposal) | Decided only by a person |
|---|---|
| Start, end, arm, direction, height, reach, path, size, speed, acceleration, repetitions, coordination, phrasing | Whether it really is a movement of the speaker |
| Cues to look at ("faster than usual", "nearly straight path") | Effort, Shape, carving, shape flow, where the movement begins |
| Forms the points can suggest: repeated hands, raised hand, touching the face, nodding | Gesture category, observed form, possible function, evidence status |

Speed and acceleration are measurements. They are not force, Effort or psychology.

## How to code one recording

1. Fill in **Recording details** first: source, date, setting, camera, permission and limitations.
2. Enter a coder ID. Use a code such as C1, not a name.
3. Turn on **Draw the tracked points on the video**. If the lines leave the speaker, reject the event.
4. Open each event, watch it, and answer whether it is a movement of the speaker. Correct the times and codes where needed.
5. Add movements the computer missed with **Add a movement at the current time**. Torso and leg movements must always be added this way.
6. Rate Effort and Shape only if you are trained to.

**For agreement between coders,** two people code the same video file separately with **Hide the computer's proposal** turned on. Otherwise the proposal pulls both towards the same answer and the agreement looks better than it is. Cortex shows another coder's decisions on an event only after you have coded it. Codes travel between computers in `shared/movement_codes.json`, through git.

## Is it a movement of the speaker?

| | |
|---|---|
| Definition | A visible change of position of one body part, or of both arms together, with a start and an end |
| Include | Gestures, posture changes, nods and head shakes |
| Exclude | Camera movement, another person's arm, tracking errors, movement hidden from view |
| Unclear cases | A hand returning to rest is its own event if there was a pause of over 0.3 s; otherwise it belongs to the gesture before it |

**Computer rule for arms:** begins when the wrist passes 0.8 shoulder widths per second, ends when it drops below 0.4 for over 0.3 s, lasts at least 0.3 s, and travels at least 0.25 shoulder widths. It never crosses a camera cut.

**Computer rule for the head:** the head swings back at least twice by 0.05 shoulder widths or more. Up and down is a nod, side to side is a shake. Speaking moves the head too, so confidence is at most 1.

**Possible tracking error:** the elbow moved over 0.4, or the wrist over 1.0, shoulder widths in a tenth of a second. These events are left out of every figure.

## Observable categories

| Category | Codes | Evidence and limits | Unclear cases |
|---|---|---|---|
| Body region | HD head, TR torso, RA/LA right/left arm, RH/LH right/left hand, RE/LE right/left leg | The part that travels furthest | Use RH/LH only when the hand moves and the arm does not |
| Side | L, R, B both, C center | B: the arms overlap for at least half of the shorter movement | Different movements at the same time: code the larger and add a note |
| Direction | 1 forward, 2 backward, 3 right, 4 left, 5 forward-right, 6 forward-left, 7 backward-right, 8 backward-left, 9 in place | The **speaker's** own directions, from start to furthest point. In place: under 0.25 shoulder widths horizontally | Forward and backward rely on depth guessed from one camera, so check them |
| Vertical change | rising, level, lowering | Recorded beside the direction | |
| Height | 1 low, 2 middle, 3 high | Wrist against its own shoulder at the furthest point. Middle: from 0.2 widths above to 0.35 below | |
| Reach (kinesphere) | 1 near, 2 mid, 3 far | Distance from the torso as a share of full reach: under 0.45, 0.45 to 0.8, over 0.8 | |
| Path | 1 straight, 2 curved, 3 circular, 4 irregular | Straight: the direct distance is at least 93% of the path. Circular: turns at least 290° one way | NA with fewer than four points |
| Coordination | 1 simultaneous, 2 successive, 3 sequential | Simultaneous: starts within 0.2 s | One body part: NA |
| Begins from | body region, or unclear | Always "unclear" from the computer | |
| Phrasing | 1 steady, 2 increasing, 3 decreasing, 4 accented, 5 rhythmic | How the energy is spread over the movement. Rhythmic: at least three turns back | NA if very short |
| Confidence | 0 low, 1 medium, 2 high | Visibility and certainty of coding, not importance | |

Size is given in **shoulder widths**, not the framework's shoulder-to-hip length, because podiums hide the hips and the model guesses them. Do not compare these sizes with studies that use torso length.

## Movement quality (trained coders only)

Each runs from −2 to +2. Zero means neither pole stands out; NA means it cannot be judged.

| Category | −2 | +2 | Look for |
|---|---|---|---|
| Weight | Light | Strong | Delicate or forceful use of the body. Speed alone is not strength |
| Space | Direct | Indirect | One focus, or attention spread over several |
| Time | Sustained | Sudden | Lingering or urgent quality. A short movement is not always sudden |
| Flow | Bound | Free | Could it be stopped at any moment, or does it run on? |
| Shape: size | Contracting | Expanding | The whole body's outline |
| Shape: vertical | Sinking | Rising | |
| Shape: sideways | Enclosing | Spreading | |
| Shape: forward and back | Retreating | Advancing | |
| Carving | 0 absent | 1 present | The body moulds the space around it |
| Shape flow | 0 absent | 1 present | The body changes in relation to itself, such as breathing |

## Gesture category

| Category | Include when | Exclude when | Example |
|---|---|---|---|
| Iconic | The movement shows an object or action being spoken of | The idea is abstract | Hands outline a size |
| Metaphoric | It gives an abstract idea a shape or place | The object is real | Two policy options placed left and right |
| Deictic | It points to a person, thing, place or idea | The finger is raised without a target | Pointing to a map |
| Beat | It keeps time with speech and has no other meaning | The words cannot be heard | A pulse on a stressed word |
| Emblem | It is a sign known in that culture | The meaning is guessed | A locally known sign |
| Regulator | It helps manage turns | Nobody else is taking part | Asking to speak |
| Adaptor | Self-touch or handling an object | It is part of a gesture | Adjusting clothing |

Code the form and the possible function separately.

## Observed form and evidence status

The page lists possible functions and what to investigate for ten forms: crossed arms, open palms, pointing finger, repeated hand movements, head nodding, leaning forward, leaning back, touching the face, hand on chest, hand raised. These are hypotheses, not translations.

| Status | Use when | Required |
|---|---|---|
| Supported | Several independent observations support the function | Evidence and other explanations |
| Possible | It fits, but alternatives remain | Other explanations |
| Undetermined | There is not enough information | Nothing |

**Example.** Observation: right arm rises from waist to shoulder height, 0.9 s, straight path. Context: overlaps with a phrase presenting a proposal. Possible function: presenting or emphasis. Other explanations: habit, managing the turn. Status: possible. Limits: one camera; no evidence of what the person feels.

## Figures

- **Per minute:** events divided by the minutes in which that body part could be seen. Not given for under 10 seconds. The framework also excludes time when the person is not speaking; Cortex cannot do that yet, because it does not analyze sound.
- **Share with both arms:** only over events where both hands were visible.
- **Baseline:** Z = (this recording − mean) ÷ standard deviation, over at least three other videos of the same person in the same setting. It shows a difference, never the reason for it.
- **Agreement:** Krippendorff's alpha, nominal or ordinal, with percentage agreement beside it, from 10 events coded by two people. Target 0.80; 0.67 to 0.80 is exploratory only. These are project targets.

The figures start from the computer's proposals without likely tracking errors. For a video in someone's profile they follow people's checks: rejected events come out, confirmed and added ones go in, and corrections are used. Where coders are split, the proposal stays. In research, state how many events were checked.

## Learning from checks

Each confirmed or rejected proposal becomes an example. For a new event Cortex finds the five most similar examples by duration, size, speed, acceleration, visibility and turns, and shows a note when at least four of the five had the same answer. It needs 20 examples with at least 5 of each answer, and it stays silent unless testing on hidden examples beats always giving the commonest answer. It advises only on whether something is a movement of the speaker, never on Effort, gesture or meaning. The advice is hidden with **Hide the computer's proposal**.

## Known limits

- One camera cannot measure depth. A hand moving straight at the camera may be missed.
- MediaPipe can attach an arm to someone standing behind the speaker while reporting high visibility. The error check catches jumps, not every case.
- Hand shapes (open palm, pointing) are not detected.
- MediaPipe's face scores are geometry. They are not FACS Action Units and have no A to E intensity.
- Tested on two American clips only: one at a podium, one seated.

## Not covered yet

Matching movements to the words being said, voice, audience response, meetings with several people, intraclass correlation for continuous measures, and training a classifier on human codes.

## Versions

Every code records the codebook version, and every result records the codebook, algorithm and model versions. Change the version in `predictor/movement.py` whenever a definition or limit changes. Do not mix codes from different versions when calculating agreement.
