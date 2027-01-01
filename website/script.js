'use strict';

// Small progressive enhancement; the site remains usable without JavaScript.
const year = document.querySelector('#year');
if (year) year.textContent = String(new Date().getFullYear());
