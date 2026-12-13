(() => {
  "use strict";

  const snow = document.getElementById("winter-snow");
  const garland = document.getElementById("winter-garland");

  for (let index = 0; index < 24; index += 1) {
    const flake = document.createElement("i");
    flake.style.setProperty("--x", `${(index * 37 + 7) % 97}%`);
    flake.style.setProperty("--fall", `${4 + (index % 5)}s`);
    flake.style.setProperty("--delay", `-${index * 0.39}s`);
    flake.style.setProperty("--flake-size", `${2 + (index % 4)}px`);
    snow.append(flake);
  }

  for (let index = 0; index < 11; index += 1) {
    const bulb = document.createElement("i");
    const offset = (index - 5) / 5;
    bulb.style.setProperty("--x", `${5 + index * 9}%`);
    bulb.style.setProperty("--drop", `${(1 - offset ** 2) * 0.28}em`);
    bulb.style.setProperty("--tilt", `${offset * -28}deg`);
    bulb.style.setProperty("--twinkle-time", `${6 + index % 4}s`);
    bulb.style.setProperty("--twinkle-delay", `-${index * 1.73}s`);
    garland.append(bulb);
  }
})();
