import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const styles = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
const watchlistStyles = readFileSync(new URL('../src/features/watchlist/watchlistCommentary.css', import.meta.url), 'utf8');
const palettes = {
  light: styles.match(/^:root\s*\{([^}]+)\}/m)?.[1],
  dark: styles.match(/^:root\[data-mantine-color-scheme="dark"\]\s*\{([^}]+)\}/m)?.[1]
};

function luminance(hex) {
  const channels = hex.slice(1).match(/../g).map((value) => {
    const channel = parseInt(value, 16) / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
}

for (const [mode, block] of Object.entries(palettes)) {
  test(`${mode} theme keeps text and financial signals readable on both panel surfaces`, () => {
    assert.ok(block, `${mode} palette is present`);
    const colors = Object.fromEntries([...block.matchAll(/(--[\w-]+):\s*(#[\da-f]{6})\s*;/gi)].map((match) => [match[1], match[2]]));
    for (const background of ['--surface', '--surface-soft']) {
      for (const foreground of ['--ink', '--ink-2', '--muted', '--teal', '--red', '--green', '--blue', '--amber']) {
        const first = luminance(colors[foreground]);
        const second = luminance(colors[background]);
        const ratio = (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
        assert.ok(ratio >= 4.5, `${mode}: ${foreground} on ${background} has contrast ${ratio.toFixed(2)}`);
      }
    }
    for (const background of ['--teal', '--red', '--green']) {
      const first = luminance(colors['--on-accent']);
      const second = luminance(colors[background]);
      const ratio = (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
      assert.ok(ratio >= 4.5, `${mode}: marker text on ${background} has contrast ${ratio.toFixed(2)}`);
    }
    assert.notEqual(colors['--red'], colors['--green'], 'up and down signals stay distinct');
  });
}

test('performance heading contrasts with its actual panel background in both themes', () => {
  const scope = styles.match(/^\.recommendation-performance\s*\{([^}]+)\}/m)?.[1];
  const foreground = styles.match(/^\.performance-title\s*\{[^}]*color:\s*([^;]+);/m)?.[1];
  const background = styles.match(/^\.performance-intro,[\s\S]*?\{[^}]*background:\s*([^;]+);/m)?.[1];
  assert.ok(scope && foreground && background, 'performance styles are present');
  for (const [mode, palette] of Object.entries(palettes)) {
    const values = Object.fromEntries([...`${palette}\n${scope}`.matchAll(/(--[\w-]+):\s*([^;]+);/g)].map((match) => [match[1], match[2].trim()]));
    const resolve = (input) => {
      let value = input.trim();
      const visited = new Set();
      while (value.startsWith('var(')) {
        const key = value.slice(4, -1);
        assert.ok(values[key] && !visited.has(key), `unresolved or cyclic color ${key}`);
        visited.add(key);
        value = values[key];
      }
      assert.match(value, /^#[\da-f]{6}$/i);
      return luminance(value);
    };
    const first = resolve(foreground);
    const second = resolve(background);
    const ratio = (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
    assert.ok(ratio >= 4.5, `${mode} performance heading contrast is ${ratio.toFixed(2)}`);
  }
});

test('shared and watchlist styles define every custom variable they consume', () => {
  const combined = styles + watchlistStyles;
  const definitions = new Set([...combined.matchAll(/(--[\w-]+)\s*:/g)].map((match) => match[1]));
  const references = new Set([...combined.matchAll(/var\((--[\w-]+)/g)].map((match) => match[1]));
  for (const name of references) {
    if (!name.startsWith('--mantine-')) {
      assert.ok(definitions.has(name), `missing theme variable ${name}`);
    }
  }
});
