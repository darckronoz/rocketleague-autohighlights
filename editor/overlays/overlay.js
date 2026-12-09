// Shared by the overlay pages.

// Every page's query gives the channel's language as lang. The editor's pages also get every text of
// [editor.texts] in settings.toml, each under its name there; ranks has one value per rank.
const query = new URLSearchParams(location.search);
document.documentElement.lang = query.get("lang") ?? "";

// Fill each .burst with sparks. The pseudo-random sequence is seeded, so every render draws the same sparks.
function fillBursts(seed) {
  let state = seed;
  const random = () => (state = (state * 1664525 + 1013904223) % 4294967296) / 4294967296;
  for (const burst of document.querySelectorAll(".burst")) {
    const count = Number(burst.dataset.sparks || 18);
    for (let i = 0; i < count; i++) {
      const spark = document.createElement("i");
      spark.className = "spark";
      spark.style.setProperty("--angle", `${(i + random()) * 360 / count}deg`);
      spark.style.setProperty("--distance", `${140 + random() * 300}px`);
      spark.style.setProperty("--length", `${30 + random() * 70}px`);
      spark.style.setProperty("--delay", `${Math.round(random() * 80)}ms`);
      burst.appendChild(spark);
    }
  }
}

// Shrink the element's font until it is at most maxWidth CSS pixels wide.
function fitWidth(element, maxWidth, minSize = 24) {
  let size = parseFloat(getComputedStyle(element).fontSize);
  while (element.scrollWidth > maxWidth && size > minSize) element.style.fontSize = `${--size}px`;
}

// Once the fonts are loaded, lay the page out with `prepare`, then tell the editor it can start drawing frames.
function whenFontsReady(prepare) {
  const faces = ["600 10px 'Barlow Condensed'", "italic 800 10px 'Barlow Condensed'", "italic 900 10px 'Barlow Condensed'"];
  Promise.all(faces.map(face => document.fonts.load(face)))
    .then(() => document.fonts.ready)
    .then(() => {
      prepare();
      document.documentElement.dataset.ready = "1";
    });
}
