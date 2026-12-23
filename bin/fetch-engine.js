/**
 * Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 OR Commercial-License
 */
/**
 * Downloads one engine file over HTTPS and compares its SHA-256 before the file gets its final name.
 * provisionEngine() in index.js is synchronous, so it runs this file as a child process:
 *   node fetch-engine.js <https address> <destination> <sha256>
 * A sha256 of "-" is for a release that the user chose through the environment: the hash is printed, not compared.
 */
'use strict';

const fs = require('fs');
const https = require('https');
const crypto = require('crypto');

function download(url, destination, expected, redirectsLeft) {
  return new Promise((resolve, reject) => {
    if (!url.startsWith('https://')) return reject(new Error('only https addresses are accepted'));
    const request = https.get(url, { headers: { 'User-Agent': 'amv-diffusion-installer' }, timeout: 30000 }, (response) => {
      const { statusCode, headers } = response;
      if (statusCode >= 300 && statusCode < 400 && headers.location) {
        response.resume();
        if (redirectsLeft === 0) return reject(new Error('too many redirects'));
        return resolve(download(new URL(headers.location, url).href, destination, expected, redirectsLeft - 1));
      }
      if (statusCode !== 200) {
        response.resume();
        return reject(new Error(`HTTP ${statusCode}`));
      }
      const part = `${destination}.${process.pid}.part`;
      const hash = crypto.createHash('sha256');
      const file = fs.createWriteStream(part);
      const fail = (err) => {
        file.destroy();
        fs.rm(part, { force: true }, () => reject(err));
      };
      response.on('data', (chunk) => hash.update(chunk));
      response.on('error', fail);
      file.on('error', fail);
      file.on('finish', () => {
        const actual = hash.digest('hex');
        if (!response.complete) return fail(new Error('the connection ended early'));
        if (expected !== '-' && actual !== expected) return fail(new Error(`SHA-256 is ${actual}, expected ${expected}`));
        fs.renameSync(part, destination);
        resolve(actual);
      });
      response.pipe(file);
    });
    request.on('timeout', () => request.destroy(new Error('no data for 30 seconds')));
    request.on('error', reject);
  });
}

const [url, destination, expected] = process.argv.slice(2);
if (!url || !destination || !expected) {
  console.error('usage: node fetch-engine.js <https address> <destination> <sha256 or ->');
  process.exit(2);
}
download(url, destination, expected, 5).then(
  (sha256) => console.log(sha256),
  (err) => {
    console.error(err.message);
    process.exit(1);
  }
);
