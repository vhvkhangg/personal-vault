# ADR-0007: Short paths and core.longpaths

Date: 2026-11-24 · Status: accepted

## Context
The old repo failed to check out on the laptop (verified); the likely cause is the
Windows 260-character path limit (inference). Deep folder trees and long file names
make this worse, and tools such as Git or Node do not all handle long paths.

## Decision
`git config --global core.longpaths true` on both machines (set 2026-11-25 on the
laptop). Keep repo paths short: flat app folders, short file names, roughly 60
characters or fewer inside the repo. The repo lives at `%USERPROFILE%\Downloads\personal-vault`.

## Consequences
- New nested folders are questioned in review.
- The UI phase may need extra care with `node_modules` depth.
