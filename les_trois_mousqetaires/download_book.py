#!/usr/bin/env python3
"""
Download the complete text of Les Trois Mousquetaires from Wikisource
"""

import json
import subprocess
import sys

# The JavaScript code to extract content from Wikisource
JS_EXTRACTION = """
(() => {
  // Get the main content container
  const content = document.querySelector('.prp-pages-output');
  if (!content) return JSON.stringify({ error: 'Content not found' });
  
  // Clone to avoid modifying the original page
  const clone = content.cloneNode(true);
  
  // Remove unwanted elements
  const unwantedSelectors = [
    '.ws-noexport',
    '.mw-editsection',
    '.navigation',
    'style',
    'script',
    'link[rel="stylesheet"]'
  ];
  
  unwantedSelectors.forEach(selector => {
    clone.querySelectorAll(selector).forEach(el => el.remove());
  });
  
  // Get the inner HTML
  const html = clone.innerHTML;
  
  // Create complete HTML document
  const fullHtml = `<!DOCTYPE html>
<html lang="fr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Les Trois Mousquetaires - Alexandre Dumas</title>
    <style>
        body {
            font-family: Georgia, 'Times New Roman', serif;
            line-height: 1.8;
            max-width: 900px;
            margin: 0 auto;
            padding: 40px 20px;
            color: #2c3e50;
            background-color: #fdfdf8;
        }
        h1, h2, h3 {
            color: #34495e;
            font-weight: normal;
        }
        h1 {
            text-align: center;
            font-size: 2.5em;
            margin-bottom: 0.5em;
            border-bottom: 3px solid #34495e;
            padding-bottom: 0.3em;
        }
        h3 {
            margin-top: 3em;
            margin-bottom: 1em;
            font-size: 1.4em;
            text-align: center;
        }
        p {
            text-align: justify;
            margin: 1.2em 0;
            text-indent: 2em;
        }
        p:first-of-type {
            text-indent: 0;
        }
        .lettrine {
            display: none;
        }
        hr {
            border: none;
            border-top: 1px solid #bdc3c7;
            margin: 3em auto;
            width: 30%;
        }
        @media print {
            body {
                max-width: none;
                padding: 20px;
            }
        }
    </style>
</head>
<body>
    <h1>Les Trois Mousquetaires</h1>
    <p style="text-align: center; font-style: italic; margin-bottom: 3em;">
        Par Alexandre Dumas<br>
        Paris, MM. Dufour et Mulat, éditeurs, 1849
    </p>

${html}

</body>
</html>`;
  
  return JSON.stringify({ html: fullHtml, length: fullHtml.length });
})();
"""

print("This script uses Chrome DevTools MCP to extract the book content.")
print("Please use the Chrome DevTools MCP evaluate_script function with the JS_EXTRACTION code above.")
print("\nThe JavaScript extraction code is:")
print(JS_EXTRACTION)
