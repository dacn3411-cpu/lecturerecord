import test from 'node:test';
import assert from 'node:assert/strict';
import { highlightTextSafely } from '../../docs/js/ui-study-pane.js';

test('highlightTextSafely escapes HTML and never splits HTML entities like &amp; or &lt;', () => {
  const input = 'A & B <script>alert(1)</script> "hello" amp lt gt quot';
  const result = highlightTextSafely(input, ['amp', 'lt', 'gt', 'quot']);

  assert.ok(!result.includes('<script>'));
  assert.ok(result.includes('A &amp; B &lt;script&gt;alert(1)&lt;/script&gt; &quot;hello&quot; '));
  assert.ok(result.includes('<mark class="term-hit">amp</mark>'));
  assert.ok(result.includes('<mark class="term-hit">lt</mark>'));
  assert.ok(result.includes('<mark class="term-hit">gt</mark>'));
  assert.ok(result.includes('<mark class="term-hit">quot</mark>'));
  // Ensure &amp; was NOT corrupted into &<mark>amp</mark>;
  assert.ok(!result.includes('&<mark'));
});

test('highlightTextSafely highlights raw terms containing HTML special characters safely', () => {
  const input = 'R&D and A<B comparison';
  const result = highlightTextSafely(input, ['R&D', 'A<B']);

  assert.equal(
    result,
    '<mark class="term-hit">R&amp;D</mark> and <mark class="term-hit">A&lt;B</mark> comparison'
  );
});
