const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {parseHTML} = require('linkedom');

const {document, Event} = parseHTML(`<html><body>
    <details class="sr-header-location">
        <summary>All locations</summary>
        <nav class="sr-location-tree">
            <div class="sr-location-branch">
                <div class="sr-location-row"><a href="/fl">Florida</a><button></button></div>
                <div class="sr-location-children">
                    <div class="sr-location-row"><a href="/gainesville">Gainesville</a><button></button></div>
                    <div class="sr-location-children"><a href="/park">Forest Park</a></div>
                </div>
            </div>
            <div class="sr-location-row"><a href="/nj">New Jersey</a></div>
        </nav>
    </details>
</body></html>`);
vm.runInNewContext(fs.readFileSync('static/js/menu.js', 'utf8'), {document});
const header = document.querySelector('details');
const [state, city] = document.querySelectorAll('button');
const [cities, places] = document.querySelectorAll('.sr-location-children');
const hover = (button, pointerType) => button.parentElement.dispatchEvent(
    Object.assign(new Event('pointerenter'), {pointerType}));
header.open = true;
assert.ok(cities.hidden && places.hidden);
for (const pointer of ['mouse', 'touch', 'pen']) {
    hover(state, pointer);
    assert.ok(cities.hidden);
    assert.equal(state.getAttribute('aria-expanded'), 'false');
}
state.click();
assert.equal(state.getAttribute('aria-expanded'), 'true');
assert.ok(!cities.hidden && places.hidden);
hover(city, 'mouse');
assert.ok(places.hidden);
city.click();
assert.ok(!places.hidden);
assert.equal(city.getAttribute('aria-expanded'), 'true');
city.click();
hover(city, 'mouse');
assert.ok(places.hidden);
assert.equal(city.getAttribute('aria-expanded'), 'false');
state.click();
hover(state, 'mouse');
assert.ok(cities.hidden);
assert.equal(state.getAttribute('aria-expanded'), 'false');
state.click();
city.click();
assert.ok(!cities.hidden && !places.hidden);
header.dispatchEvent(new Event('toggle'));
assert.ok(cities.hidden && places.hidden);
assert.equal(city.previousElementSibling.getAttribute('href'), '/gainesville');
header.dispatchEvent(Object.assign(new Event('keydown'), {key: 'Escape'}));
assert.equal(header.open, false);
header.open = true;
document.body.click();
assert.equal(header.open, false);
console.log('Location mouse, touch, and keyboard navigation passed.');
