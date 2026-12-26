#!/bin/bash
# Build FindMyReader.app. macOS ties the permission to this exact build, so
# after rebuilding you must remove and re-add it in System Settings > Privacy &
# Security > System & App Protection Override.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p FindMyReader.app/Contents/MacOS
cp Info.plist FindMyReader.app/Contents/Info.plist
swiftc -O FindMyReader.swift -o FindMyReader.app/Contents/MacOS/FindMyReader
codesign --force -s - FindMyReader.app
