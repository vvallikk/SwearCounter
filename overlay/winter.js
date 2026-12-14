(() => {
  "use strict";

  const snow = document.getElementById("winter-snow");
  const garland = document.getElementById("winter-garland");

  // Sample once per scene. Negative delays start each flake mid-flight.
  for (let index = 0; index < 32; index += 1) {
    const flake = document.createElement("i");
    const depth = Math.random();
    const duration = 8 - 4 * depth + Math.random() * 2;
    const wind = (Math.random() - .5) * .46;
    flake.style.setProperty("--x", `${Math.random() * 100}%`);
    flake.style.setProperty("--fall", `${duration}s`);
    flake.style.setProperty("--delay", `-${Math.random() * duration}s`);
    flake.style.setProperty("--flake-size", `${1.5 + depth * 3.2}px`);
    flake.style.setProperty("--wind", `${wind}em`);
    flake.style.setProperty("--sway", `${wind / 2 + (Math.random() - .5) * .24}em`);
    flake.style.opacity = .35 + depth * .6;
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
