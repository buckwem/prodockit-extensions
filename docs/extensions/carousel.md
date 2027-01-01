---
icon: lucide/gallery-horizontal
---

{{ pdk_heading_counter_reset(page) }}

# Card carousel

Turn an ordinary grid of cards into a responsive, infinitely wrapping carousel.
The carousel accepts **any number of cards**. Five cards arranged as three plus
two is just one example: the card count and the number visible at once are
independent.

## Enable the carousel

Every carousel uses Prodockit's managed `docs/stylesheets/pdk.css` for its
layout and appearance, and `docs/javascripts/pdk.js` for its controls and
movement. Projects prepared with Adopt already load both files. After
upgrading Prodockit, refresh them:

```bash
pdk shared-files --apply
```

For a manually configured project, load the managed files in `zensical.toml`
and enable Markdown inside HTML containers:

```toml
[project]
extra_css = ["stylesheets/pdk.css"]
extra_javascript = ["javascripts/pdk.js"]

[project.markdown_extensions.md_in_html]
```

Keep any existing stylesheet, JavaScript and Markdown-extension settings when
adding these entries. The files ship in the Prodockit wheel and use the existing
shared-file manifest and adoption mechanisms; there is no carousel library or
runtime CDN dependency. Existing template projects receive them through their
normal package upgrade and `pdk shared-files --apply` workflow.

To customise a carousel, copy the relevant rules or variables from `pdk.css`
into your project's `docs/stylesheets/extra.css` and edit them there.
Adopt already loads `extra.css` after `pdk.css`, so your overrides take
precedence and survive a shared-file refresh. If you configure the site
manually, keep that order and retain any other stylesheet entries.

```toml
[project]
extra_css = ["stylesheets/pdk.css", "stylesheets/extra.css"]
```

## Write the Markdown

Add `pdk-carousel` to an existing `grid cards` container and give it a meaningful
accessible name. Its direct list items become the carousel sequence in source
order, regardless of how many grid rows they originally occupied.

Open **Source** for the markup and a copyable `extra.css` override for each example.
**Implementation** shows the working carousel.

### Live example: five cards

Use the small **left and right arrow buttons** at the bottom of the cards, drag a card body with the mouse,
or focus an arrow button and press the left or right arrow key. The sequence wraps in both directions. On touchscreens,
swipe horizontally over the card body; links and form controls retain their
normal interaction. Drag farther to move through several cards in one gesture.

=== "Implementation"

    <div class="grid cards pdk-carousel pdk-carousel-tiles" markdown data-carousel-label="Featured resources">

    -   __Explore__

        Find your starting point.

        [Read the overview](../authoring.md)

    -   __Write__

        Structure your document with clear headings. Give each section a meaningful
        title so readers can find the information they need.

        [Use headings](headings.md)

    -   __Connect__

        Link to sections, figures and tables.

        [Add cross-references](refs.md)

    -   __Reference__

        Cite your sources consistently.

        [Use a bibliography](bibliography.md)

    -   __Publish__

        Share your work online and in print.

        [Generate a PDF](../pdf.md)

    </div>

=== "Source"

    The managed `docs/stylesheets/pdk.css` supplies the carousel layout, arrow
    buttons and position label. It also defines the print layout used by
    `pdk-carousel-tiles`.

    ```md
    <div class="grid cards pdk-carousel pdk-carousel-tiles" markdown data-carousel-label="Featured resources">

    -   __Explore__

        Find your starting point.

        [Read the overview](../authoring.md)

    -   __Write__

        Structure your document with clear headings. Give each section a meaningful
        title so readers can find the information they need.

        [Use headings](headings.md)

    -   __Connect__

        Link to sections, figures and tables.

        [Add cross-references](refs.md)

    -   __Reference__

        Cite your sources consistently.

        [Use a bibliography](bibliography.md)

    -   __Publish__

        Share your work online and in print.

        [Generate a PDF](../pdf.md)

    </div>
    ```

    **Override in `docs/stylesheets/extra.css`**

    Copy the button size and corner radius variables from `pdk.css` to make
    the arrows larger and rounder on the Featured resources carousel.

    ```css
    .pdk-carousel[data-carousel-label="Featured resources"] {
      --pdk-carousel-button-size: 2rem;
      --pdk-carousel-button-radius: 0.5rem;
    }
    ```

### Live example: countries, three cards wide

Choose a photograph or country name to open that country in Wikipedia. This
six-card carousel shows three equal-height image tiles on a desktop page and
fewer on narrow screens. The photos are local 640 × 426 pixel JPEGs, cropped to
a consistent landscape shape, with photographer credits below each tile. The photos fill each card edge to
edge, with an 8-pixel gap between neighbouring cards.

=== "Implementation"

    <div class="grid cards pdk-carousel pdk-carousel-tiles" markdown data-carousel-label="Explore countries" data-carousel-visible="3" data-carousel-min-width="160" data-carousel-gap="8" data-carousel-image-fill="true" data-carousel-position="false">

    - [![The clock face and Gothic tower of Big Ben in London](../assets/carousel/united-kingdom.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/United_Kingdom)

        [__United Kingdom__](https://en.wikipedia.org/wiki/United_Kingdom)

        <small>Photo: [enrico bet](https://unsplash.com/photos/big-ben-london-MdJq0zFUwrw) / Unsplash</small>

    - [![The Eiffel Tower above the River Seine in Paris](../assets/carousel/france.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/France)

        [__France__](https://en.wikipedia.org/wiki/France)

        <small>Photo: [Chris Karidis](https://unsplash.com/photos/eiffel-tower-paris-france-nnzkZNYWHaU) / Unsplash</small>

    - [![The Colosseum in Rome](../assets/carousel/italy.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/Italy)

        [__Italy__](https://en.wikipedia.org/wiki/Italy)

        <small>Photo: [Sarah Doffman](https://unsplash.com/photos/colosseum-rome-TC73XlNiDeM) / Unsplash</small>

    - [![Snow-capped Mount Fuji above a lake and town](../assets/carousel/japan.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/Japan)

        [__Japan__](https://en.wikipedia.org/wiki/Japan)

        <small>Photo: [Bryan Heng](https://unsplash.com/photos/mount-fuji-above-lake-in-japan-J8HzbBdqdV0) / Unsplash</small>

    - [![The Brandenburg Gate in Berlin](../assets/carousel/germany.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/Germany)

        [__Germany__](https://en.wikipedia.org/wiki/Germany)

        <small>Photo: [Claudio Schwarz](https://unsplash.com/photos/brandenburg-gate-berlin-cQ41AMy31Zw) / Unsplash</small>

    - [![The sails of the Sydney Opera House at sunset](../assets/carousel/australia.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/Australia)

        [__Australia__](https://en.wikipedia.org/wiki/Australia)

        <small>Photo: [Johnny Bhalla](https://unsplash.com/photos/sydney-opera-house-DLbCETd599Y) / Unsplash</small>

    </div>

=== "Source"

    The managed `docs/stylesheets/pdk.css` supplies the carousel layout and
    arrows. Its `pdk-carousel-image` and image-fill rules size the photos and
    let them reach the card edges while keeping the captions inset.

    ```md
    <div class="grid cards pdk-carousel pdk-carousel-tiles" markdown data-carousel-label="Explore countries" data-carousel-visible="3" data-carousel-min-width="160" data-carousel-gap="8" data-carousel-image-fill="true" data-carousel-position="false">

    - [![The clock face and Gothic tower of Big Ben in London](../assets/carousel/united-kingdom.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/United_Kingdom)

        [__United Kingdom__](https://en.wikipedia.org/wiki/United_Kingdom)

        <small>Photo: [enrico bet](https://unsplash.com/photos/big-ben-london-MdJq0zFUwrw) / Unsplash</small>

    - [![The Eiffel Tower above the River Seine in Paris](../assets/carousel/france.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/France)

        [__France__](https://en.wikipedia.org/wiki/France)

        <small>Photo: [Chris Karidis](https://unsplash.com/photos/eiffel-tower-paris-france-nnzkZNYWHaU) / Unsplash</small>

    - [![The Colosseum in Rome](../assets/carousel/italy.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/Italy)

        [__Italy__](https://en.wikipedia.org/wiki/Italy)

        <small>Photo: [Sarah Doffman](https://unsplash.com/photos/colosseum-rome-TC73XlNiDeM) / Unsplash</small>

    - [![Snow-capped Mount Fuji above a lake and town](../assets/carousel/japan.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/Japan)

        [__Japan__](https://en.wikipedia.org/wiki/Japan)

        <small>Photo: [Bryan Heng](https://unsplash.com/photos/mount-fuji-above-lake-in-japan-J8HzbBdqdV0) / Unsplash</small>

    - [![The Brandenburg Gate in Berlin](../assets/carousel/germany.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/Germany)

        [__Germany__](https://en.wikipedia.org/wiki/Germany)

        <small>Photo: [Claudio Schwarz](https://unsplash.com/photos/brandenburg-gate-berlin-cQ41AMy31Zw) / Unsplash</small>

    - [![The sails of the Sydney Opera House at sunset](../assets/carousel/australia.jpg){ .pdk-carousel-image width="640" height="426" loading="lazy" }](https://en.wikipedia.org/wiki/Australia)

        [__Australia__](https://en.wikipedia.org/wiki/Australia)

        <small>Photo: [Johnny Bhalla](https://unsplash.com/photos/sydney-opera-house-DLbCETd599Y) / Unsplash</small>

    </div>
    ```

    **Override in `docs/stylesheets/extra.css`**

    Copy the image aspect-ratio rule from `pdk.css` and set it to `16 / 9` for
    a wider crop on the Explore countries carousel.

    ```css
    .pdk-carousel[data-carousel-label="Explore countries"] .pdk-carousel-image {
      aspect-ratio: 16 / 9;
    }
    ```

Use `data-carousel-visible="3" data-carousel-min-width="160"` for this compact
three-card layout. Add `data-carousel-image-fill="true" data-carousel-gap="8"`
for edge-to-edge photos and a small gap. Add the `pdk-carousel-image` class to card images to keep
their displayed dimensions consistent. The `pdk-carousel-tiles` class keeps
these short picture cards together on a printed page. The picture and country-name links
remain usable, while dragging a picture or the card body moves the carousel.

### Live example: linked names over background photos

Select a country name to open its Wikipedia article, or drag the photo to move
through the carousel. Each card uses the same photograph as the example above,
with the link centred over it on a dark background for contrast.

=== "Implementation"

    <div class="grid cards pdk-carousel pdk-carousel-tiles country-photo-carousel" data-carousel-label="Countries with background photos" data-carousel-visible="3" data-carousel-min-width="160" data-carousel-gap="8" data-carousel-position="false">
    <ul>
    <li><a class="united-kingdom" href="https://en.wikipedia.org/wiki/United_Kingdom">United Kingdom</a></li>
    <li><a class="france" href="https://en.wikipedia.org/wiki/France">France</a></li>
    <li><a class="italy" href="https://en.wikipedia.org/wiki/Italy">Italy</a></li>
    <li><a class="japan" href="https://en.wikipedia.org/wiki/Japan">Japan</a></li>
    <li><a class="germany" href="https://en.wikipedia.org/wiki/Germany">Germany</a></li>
    <li><a class="australia" href="https://en.wikipedia.org/wiki/Australia">Australia</a></li>
    </ul>
    </div>

=== "Source"

    The managed `docs/stylesheets/pdk.css` supplies the card and label styles.
    The photo assignments go in `docs/stylesheets/extra.css`.

    ```html
    <div class="grid cards pdk-carousel pdk-carousel-tiles country-photo-carousel" data-carousel-label="Countries with background photos" data-carousel-visible="3" data-carousel-min-width="160" data-carousel-gap="8" data-carousel-position="false">
    <ul>
    <li><a class="united-kingdom" href="https://en.wikipedia.org/wiki/United_Kingdom">United Kingdom</a></li>
    <li><a class="france" href="https://en.wikipedia.org/wiki/France">France</a></li>
    <li><a class="italy" href="https://en.wikipedia.org/wiki/Italy">Italy</a></li>
    <li><a class="japan" href="https://en.wikipedia.org/wiki/Japan">Japan</a></li>
    <li><a class="germany" href="https://en.wikipedia.org/wiki/Germany">Germany</a></li>
    <li><a class="australia" href="https://en.wikipedia.org/wiki/Australia">Australia</a></li>
    </ul>
    </div>
    ```

    **Background-photo styles in `docs/stylesheets/pdk.css`**

    The `country-photo-carousel` rules crop the background photos, centre the
    link labels and style their keyboard focus.
    `cover` fills the tile and crops the photo as needed. Adjust `min-height`
    to change the tile height. The dark label keeps the white link readable
    over both bright and dark parts of the photo.

    ```css
    .grid.cards.pdk-carousel.country-photo-carousel > ul > li {
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 8rem;
      padding: 0.75rem;
      background: #222 var(--country-photo, none) center / cover no-repeat;
      print-color-adjust: exact;
    }

    .grid.cards.country-photo-carousel > ul > li > a {
      padding: 0.25em 0.65em;
      border-radius: 0.2rem;
      background-color: #222;
      color: #fff;
      font-weight: 700;
      text-align: center;
      text-decoration: underline;
    }

    .country-photo-carousel > ul > li > a:focus-visible {
      outline: 2px solid #fff;
      outline-offset: -4px;
    }
    ```

    **Photo assignments in `docs/stylesheets/extra.css`**

    Place the photos in `docs/assets/carousel/`. Each `:has()` rule pairs
    the link's class with the photo for that card. The paths are relative
    to `extra.css`.

    ```css
    .country-photo-carousel li:has(> a.united-kingdom) {
      --country-photo: url("../assets/carousel/united-kingdom.jpg");
    }
    .country-photo-carousel li:has(> a.france) {
      --country-photo: url("../assets/carousel/france.jpg");
    }
    .country-photo-carousel li:has(> a.italy) {
      --country-photo: url("../assets/carousel/italy.jpg");
    }
    .country-photo-carousel li:has(> a.japan) {
      --country-photo: url("../assets/carousel/japan.jpg");
    }
    .country-photo-carousel li:has(> a.germany) {
      --country-photo: url("../assets/carousel/germany.jpg");
    }
    .country-photo-carousel li:has(> a.australia) {
      --country-photo: url("../assets/carousel/australia.jpg");
    }
    ```

    **Override in `docs/stylesheets/extra.css`**

    For example, save `edinburgh.jpg` in `docs/assets/carousel/`, then add these
    rules to `docs/stylesheets/extra.css` to replace the United Kingdom photo
    and change the label background on that card.

    ```css
    .country-photo-carousel li:has(> a.united-kingdom) {
      --country-photo: url("../assets/carousel/edinburgh.jpg");
    }

    .grid.cards.country-photo-carousel > ul > li > a.united-kingdom {
      background-color: #253b58;
    }
    ```

### Live example: automatic rotation

This separate seven-card example shows half-card previews on both edges and
slides smoothly to the next card every four seconds. Hovering over it,
focusing any of its content, or hiding the browser tab pauses rotation. Use
**P** while a carousel arrow has focus to keep it paused after leaving. The
pause button is hidden in this example with `data-carousel-pause="false"`;
omit that option to show the pause/resume button.
Reduced-motion preferences disable automatic rotation and transitions.
The cards progress from white to dark grey; the four darkest cards use white
text to maintain readable contrast.

=== "Implementation"

    <div class="grid cards pdk-carousel pdk-carousel-tiles weekly-contrast" data-carousel-label="Weekly ideas" data-carousel-visible="2" data-carousel-peek="true" data-carousel-position="false" data-carousel-pause="false" data-carousel-autoplay="true" data-carousel-interval="4000">
    <ul>
    <li style="--weekly-card-bg: #ffffff; --weekly-card-text: #000000;"><p><strong>Monday</strong></p><p>Choose a topic.</p></li>
    <li style="--weekly-card-bg: #dddddd; --weekly-card-text: #000000;"><p><strong>Tuesday</strong></p><p>Gather evidence.</p></li>
    <li style="--weekly-card-bg: #bbbbbb; --weekly-card-text: #000000;"><p><strong>Wednesday</strong></p><p>Make an outline.</p></li>
    <li style="--weekly-card-bg: #747474; --weekly-card-text: #ffffff;"><p><strong>Thursday</strong></p><p>Write a first draft.</p></li>
    <li style="--weekly-card-bg: #626262; --weekly-card-text: #ffffff;"><p><strong>Friday</strong></p><p>Review the argument.</p></li>
    <li style="--weekly-card-bg: #4a4a4a; --weekly-card-text: #ffffff;"><p><strong>Saturday</strong></p><p>Check the references.</p></li>
    <li style="--weekly-card-bg: #333333; --weekly-card-text: #ffffff;"><p><strong>Sunday</strong></p><p>Publish and share.</p></li>
    </ul>
    </div>

=== "Source"

    The managed `docs/stylesheets/pdk.css` supplies the carousel layout, arrows
    and widths for the half-card previews. The markup sets the colours for each card.

    ```html
    <div class="grid cards pdk-carousel pdk-carousel-tiles weekly-contrast" data-carousel-label="Weekly ideas" data-carousel-visible="2" data-carousel-peek="true" data-carousel-position="false" data-carousel-pause="false" data-carousel-autoplay="true" data-carousel-interval="4000">
    <ul>
    <li style="--weekly-card-bg: #ffffff; --weekly-card-text: #000000;"><p><strong>Monday</strong></p><p>Choose a topic.</p></li>
    <li style="--weekly-card-bg: #dddddd; --weekly-card-text: #000000;"><p><strong>Tuesday</strong></p><p>Gather evidence.</p></li>
    <li style="--weekly-card-bg: #bbbbbb; --weekly-card-text: #000000;"><p><strong>Wednesday</strong></p><p>Make an outline.</p></li>
    <li style="--weekly-card-bg: #747474; --weekly-card-text: #ffffff;"><p><strong>Thursday</strong></p><p>Write a first draft.</p></li>
    <li style="--weekly-card-bg: #626262; --weekly-card-text: #ffffff;"><p><strong>Friday</strong></p><p>Review the argument.</p></li>
    <li style="--weekly-card-bg: #4a4a4a; --weekly-card-text: #ffffff;"><p><strong>Saturday</strong></p><p>Check the references.</p></li>
    <li style="--weekly-card-bg: #333333; --weekly-card-text: #ffffff;"><p><strong>Sunday</strong></p><p>Publish and share.</p></li>
    </ul>
    </div>
    ```

    **Custom CSS in `docs/stylesheets/extra.css`**

    The `weekly-contrast` rules apply the background and text colours from the markup.
    The print rules also set the colours by card position for PDF output.

    ```css
    .grid.cards.weekly-contrast > ul > li {
      background-color: var(--weekly-card-bg) !important;
      color: var(--weekly-card-text) !important;
    }
    .grid.cards.weekly-contrast > ul > li p,
    .grid.cards.weekly-contrast > ul > li strong {
      color: var(--weekly-card-text) !important;
    }

    /* Pandoc does not preserve custom properties on list items. Supply the
       original weekly tones by source order for the static PDF list. */
    @media print {
      .weekly-contrast > ul > li:nth-child(1) { --weekly-card-bg: #ffffff; --weekly-card-text: #000000; }
      .weekly-contrast > ul > li:nth-child(2) { --weekly-card-bg: #dddddd; --weekly-card-text: #000000; }
      .weekly-contrast > ul > li:nth-child(3) { --weekly-card-bg: #bbbbbb; --weekly-card-text: #000000; }
      .weekly-contrast > ul > li:nth-child(4) { --weekly-card-bg: #747474; --weekly-card-text: #ffffff; }
      .weekly-contrast > ul > li:nth-child(5) { --weekly-card-bg: #626262; --weekly-card-text: #ffffff; }
      .weekly-contrast > ul > li:nth-child(6) { --weekly-card-bg: #4a4a4a; --weekly-card-text: #ffffff; }
      .weekly-contrast > ul > li:nth-child(7) { --weekly-card-bg: #333333; --weekly-card-text: #ffffff; }
    }
    ```

    **Override in `docs/stylesheets/extra.css`**

    Adapt the keyboard-focus rule from `pdk.css` to give the Weekly ideas
    carousel a thicker blue outline when a reader tabs to its controls.

    ```css
    .pdk-carousel.weekly-contrast :focus-visible {
      outline: 3px solid #0066cc;
    }
    ```

Keyboard arrows apply only to the carousel region and its controls, so links,
text inputs and other card content keep their normal keyboard behaviour.
Offscreen cards and decorative previews are hidden from the accessibility tree
and keyboard focus.
Manual navigation announces the visible card numbers; autoplay does not
repeatedly interrupt screen-reader users. The visible count and list of card
numbers appear below the cards unless `data-carousel-position="false"`.

### Live example: numbered cards without wrapping

Follow the Eiffel Tower construction through 18 dated photographs, from
10 August 1887 to 12 March 1889. Each card has a top-right badge from `1/18`
to `18/18`. Use the arrows or drag to move through the sequence; navigation
stops at the first and last window. Six equal-height cards appear on wide
screens, with an 8-pixel gap and fewer cards on narrow screens.

=== "Implementation"

    <div class="grid cards pdk-carousel pdk-carousel-tiles eiffel-construction" markdown data-carousel-label="Eiffel Tower construction" data-carousel-badges="true" data-carousel-badge-corner="top-right" data-carousel-loop="false" style="--pdk-carousel-badge-color: #fff; --pdk-carousel-badge-bg: rgba(0, 0, 0, 0.75);" data-carousel-visible="6" data-carousel-min-width="80" data-carousel-gap="8" data-carousel-image-fill="true" data-carousel-position="false">

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 10 August 1887, stage 1 of 18" style="left: -0%; top: -0%;" loading="lazy"></span>

        __10 August 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 9 September 1887, stage 2 of 18" style="left: -100%; top: -0%;" loading="lazy"></span>

        __9 September 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 8 October 1887, stage 3 of 18" style="left: -200%; top: -0%;" loading="lazy"></span>

        __8 October 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 10 November 1887, stage 4 of 18" style="left: -300%; top: -0%;" loading="lazy"></span>

        __10 November 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 December 1887, stage 5 of 18" style="left: -400%; top: -0%;" loading="lazy"></span>

        __14 December 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 15 March 1888, stage 6 of 18" style="left: -500%; top: -0%;" loading="lazy"></span>

        __15 March 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 10 April 1888, stage 7 of 18" style="left: -600%; top: -0%;" loading="lazy"></span>

        __10 April 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 10 May 1888, stage 8 of 18" style="left: -700%; top: -0%;" loading="lazy"></span>

        __10 May 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, June 1888, stage 9 of 18" style="left: -800%; top: -0%;" loading="lazy"></span>

        __June 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, July 1888, stage 10 of 18" style="left: -0%; top: -100%;" loading="lazy"></span>

        __July 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 August 1888, stage 11 of 18" style="left: -100%; top: -100%;" loading="lazy"></span>

        __14 August 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 September 1888, stage 12 of 18" style="left: -200%; top: -100%;" loading="lazy"></span>

        __14 September 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 October 1888, stage 13 of 18" style="left: -300%; top: -100%;" loading="lazy"></span>

        __14 October 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 November 1888, stage 14 of 18" style="left: -400%; top: -100%;" loading="lazy"></span>

        __14 November 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 26 December 1888, stage 15 of 18" style="left: -500%; top: -100%;" loading="lazy"></span>

        __26 December 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 20 January 1889, stage 16 of 18" style="left: -600%; top: -100%;" loading="lazy"></span>

        __20 January 1889__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 12 February 1889, stage 17 of 18" style="left: -700%; top: -100%;" loading="lazy"></span>

        __12 February 1889__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 12 March 1889, stage 18 of 18" style="left: -800%; top: -100%;" loading="lazy"></span>

        __12 March 1889__

    </div>

=== "Source"

    The managed `docs/stylesheets/pdk.css` supplies the carousel layout, arrows
    and numbered badges. The markup sets the badge colours and the image offset
    for each stage.

    ```md
    <div class="grid cards pdk-carousel pdk-carousel-tiles eiffel-construction" markdown data-carousel-label="Eiffel Tower construction" data-carousel-badges="true" data-carousel-badge-corner="top-right" data-carousel-loop="false" style="--pdk-carousel-badge-color: #fff; --pdk-carousel-badge-bg: rgba(0, 0, 0, 0.75);" data-carousel-visible="6" data-carousel-min-width="80" data-carousel-gap="8" data-carousel-image-fill="true" data-carousel-position="false">

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 10 August 1887, stage 1 of 18" style="left: -0%; top: -0%;" loading="lazy"></span>

        __10 August 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 9 September 1887, stage 2 of 18" style="left: -100%; top: -0%;" loading="lazy"></span>

        __9 September 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 8 October 1887, stage 3 of 18" style="left: -200%; top: -0%;" loading="lazy"></span>

        __8 October 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 10 November 1887, stage 4 of 18" style="left: -300%; top: -0%;" loading="lazy"></span>

        __10 November 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 December 1887, stage 5 of 18" style="left: -400%; top: -0%;" loading="lazy"></span>

        __14 December 1887__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 15 March 1888, stage 6 of 18" style="left: -500%; top: -0%;" loading="lazy"></span>

        __15 March 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 10 April 1888, stage 7 of 18" style="left: -600%; top: -0%;" loading="lazy"></span>

        __10 April 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 10 May 1888, stage 8 of 18" style="left: -700%; top: -0%;" loading="lazy"></span>

        __10 May 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, June 1888, stage 9 of 18" style="left: -800%; top: -0%;" loading="lazy"></span>

        __June 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, July 1888, stage 10 of 18" style="left: -0%; top: -100%;" loading="lazy"></span>

        __July 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 August 1888, stage 11 of 18" style="left: -100%; top: -100%;" loading="lazy"></span>

        __14 August 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 September 1888, stage 12 of 18" style="left: -200%; top: -100%;" loading="lazy"></span>

        __14 September 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 October 1888, stage 13 of 18" style="left: -300%; top: -100%;" loading="lazy"></span>

        __14 October 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 14 November 1888, stage 14 of 18" style="left: -400%; top: -100%;" loading="lazy"></span>

        __14 November 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 26 December 1888, stage 15 of 18" style="left: -500%; top: -100%;" loading="lazy"></span>

        __26 December 1888__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 20 January 1889, stage 16 of 18" style="left: -600%; top: -100%;" loading="lazy"></span>

        __20 January 1889__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 12 February 1889, stage 17 of 18" style="left: -700%; top: -100%;" loading="lazy"></span>

        __12 February 1889__

    - <span class="eiffel-construction-stage"><img src="../assets/carousel/eiffel-construction.jpg" alt="Eiffel Tower under construction, 12 March 1889, stage 18 of 18" style="left: -800%; top: -100%;" loading="lazy"></span>

        __12 March 1889__

    </div>
    ```

    **Custom CSS in `docs/stylesheets/extra.css`**

    The `eiffel-construction` and `eiffel-construction-stage` rules crop the
    stages from the shared image and size the badges and captions for screen and print.

    ```css
    .eiffel-construction {
      --pdk-carousel-badge-font-size: 0.575rem;
      --pdk-carousel-badge-padding: 0.1rem 0.325rem;
      --pdk-carousel-badge-inset: 0.15rem;
    }

    /* Show the supplied historical montage as 18 consecutive card viewports.
       Keep the original JPEG intact; every stage shares the same cached asset. */
    .eiffel-construction-stage {
      position: relative;
      display: block;
      height: 0;
      padding-top: 215%;
      overflow: hidden;
    }
    .eiffel-construction-stage img {
      position: absolute;
      display: block;
      width: 900%;
      max-width: none;
      height: 200%;
    }
    @media print {
      .eiffel-construction-stage {
        width: 100%;
        height: 0;
        padding-top: 215%;
      }
      .eiffel-construction-stage img {
        max-width: none !important;
        max-height: none !important;
        height: auto;
        margin: 0 !important;
        object-fit: fill !important;
      }
    }

    @media print {
      .grid.cards.eiffel-construction > ul { gap: 8px !important; }
      .grid.cards.eiffel-construction > ul > li { padding: 4px !important; }
      .grid.cards.eiffel-construction > ul > li > p { margin: 0 0 4px !important; }
    }

    .md-typeset .grid.cards.eiffel-construction > ul > li > p:not(:first-child) {
      padding-inline: 0.2rem;
      font-size: 0.45rem;
      line-height: 1.4;
      white-space: nowrap;
    }
    @media print {
      .grid.cards.eiffel-construction > ul > li > p:not(:first-child) {
        font-size: 6.5pt !important;
        line-height: 1.3;
        white-space: nowrap;
      }
    }
    ```

    **Override in `docs/stylesheets/extra.css`**

    Copy the badge size and corner radius variables from `pdk.css` to make
    the numbers larger and give the badges squarer corners on the Eiffel
    Tower construction carousel.

    ```css
    .pdk-carousel.eiffel-construction {
      --pdk-carousel-badge-font-size: 0.7rem;
      --pdk-carousel-badge-radius: 0.2rem;
    }
    ```

Source: supplied PublicDomainArchive montage; dates follow the original
captions. [View the complete construction sequence](../assets/carousel/eiffel-construction.jpg).

Enable badges with `data-carousel-badges="true"`. Choose any of
`top-left`, `top-right`, `bottom-left` or `bottom-right` with
`data-carousel-badge-corner`; an omitted or invalid corner uses `top-right`.
Each badge keeps its original card number as the carousel moves. Badges are
independent of the optional position label below the carousel.

Set `data-carousel-loop="false"` to stop wrapping. This differs from
`data-carousel-autoplay="false"`, which turns off automatic advancement.
You can combine finite navigation with autoplay; rotation stops at the final
window. Navigating back allows automatic advancement again unless paused.
With half-card previews enabled, the first and last windows leave the missing
neighbour's side empty instead of repeating a card.

Override the badge styles in `stylesheets/extra.css`, or set them on an
individual carousel as above:

```css
.pdk-carousel {
  --pdk-carousel-badge-color: #ffffff;
  --pdk-carousel-badge-bg: rgba(0, 0, 0, 0.75);
  --pdk-carousel-badge-inset: 0.5rem;
  --pdk-carousel-badge-padding: 0.15rem 0.45rem;
  --pdk-carousel-badge-font-size: 0.75rem;
  --pdk-carousel-badge-radius: 1rem;
}
```

Bottom badges sit above the arrow-control row. Choose text and background
colours that remain legible over your pictures.
Badges do not receive focus or intercept clicks and dragging; assistive
technology uses each slide's existing position label. Badges are hidden in
browser print and absent from generated PDFs, which retain every original
card once in source order. Without JavaScript, cards remain a static grid.

## Configure only when needed

Use \ref{tab-carousel-options} to set a carousel's accessible name, visible
card count and optional automatic rotation.

| Attribute | Default | Behaviour |
|---|---|---|
| `data-carousel-label` | `Cards` | Accessible name; use a descriptive name for each carousel. An existing `aria-label` or `aria-labelledby` takes precedence. |
| `data-carousel-visible` | `3` | Maximum visible cards, a positive integer. Narrow containers show fewer cards, aiming for at least 224 pixels per card. The total number of cards has no fixed limit. |
| `data-carousel-gap` | `16` | Space between cards in pixels, from 0 to 64. Use `8` for a small gap between picture tiles. |
| `data-carousel-image-fill` | `false` | Set to `true` for photos that fill each card edge to edge; titles and credits retain their own inset. |
| `data-carousel-min-width` | `224` | Preferred minimum card width in pixels, at least 80. Use `160` for compact three-wide picture tiles. Narrower viewports can still shrink the final single card. |
| `data-carousel-badges` | `false` | Set to `true` for an `index/total` badge on each card. |
| `data-carousel-badge-corner` | `top-right` | Badge placement: `top-left`, `top-right`, `bottom-left` or `bottom-right`. |
| `data-carousel-loop` | `true` | Set to `false` to stop at each end. Finite autoplay stops at the final window. |
| `data-carousel-position` | `true` | Set to `false` to hide the visible “Cards 1, 2 of 5” label. Accessible position announcements for manual navigation remain available. |
| `data-carousel-peek` | `false` | Set to `true` to show half of the neighbouring card on each edge. Preview cards are decorative; use an arrow or drag to bring them into view. |
| `data-carousel-duration` | `600` | Sliding duration in milliseconds, from 0 (instant) to 2000. Automatic rotation uses the same smooth transition across the loop boundary. |
| `data-carousel-pause` | `true` | Set to `false` to hide the pause/resume button when automatic rotation is enabled. Press **P** while an arrow has focus to pause or resume. |
| `data-carousel-autoplay` | `false` | Set to `true` for automatic advancement. Infinite wrapping also works without autoplay. |
| `data-carousel-interval` | `5000` | Milliseconds between automatic advances; values below 1000 are clamped to 1000. Invalid values use 5000. |
/// table-caption | <
    attrs: {id: tab-carousel-options}

Carousel options
///

Each carousel has independent controls and state. Empty grids remain unchanged;
when all cards fit, navigation and automatic rotation are disabled. All cards have the same height, measured from the tallest original card at the
current width, so the carousel stays steady as it moves. The smooth sliding
transition also works at the loop boundary. Decorative edge copies are inert,
hidden from assistive technology and excluded from print; their IDs and local
references are remapped to avoid duplicates. Original card DOM order stays unchanged.

## Print and PDF

Without JavaScript, or in browsers lacking the required enhancement APIs, the
complete ordinary grid remains available. Browser print shows every original
card once in source order and removes carousel controls, clipping and animation,
even after the carousel has advanced.

`pdk pdf` consumes the static card HTML without running JavaScript. It prints
all original cards in rows matching the authored visible-card count:
`data-carousel-visible="2"` prints two across, and `"3"` prints three across
(the default). Partial final rows retain their column widths. Browser print
uses the number of full cards currently visible on screen; decorative half-card
previews do not add columns. Long cards may continue onto another page.
Ordinary grid cards keep their existing PDF layout.

## Style the arrow buttons

Add overrides to `docs/stylesheets/extra.css` to change the small translucent
grey buttons and black arrows at the bottom corners of the cards. Scope the selector to a particular carousel class
when different carousels need different styles.

```css
.pdk-carousel {
  --pdk-carousel-button-bg: rgba(238, 238, 238, 0.75);
  --pdk-carousel-button-color: #000000;
  --pdk-carousel-button-hover-bg: rgba(221, 221, 221, 0.9);
  --pdk-carousel-button-border: #cccccc;
  --pdk-carousel-button-size: 1.6rem;
  --pdk-carousel-button-radius: 0.2rem;
}
```
