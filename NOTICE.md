# Third-party notice

The Bilibili resolver flow and the provider/scoring approach used by the lyric
search in this experiment were derived from the local Listen2 project at
`G:\app\listen2\listen2`, which in turn is based on Listen1.

Listen1 is distributed under the MIT License:

Copyright (c) 2016 Listen 1

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## sherpa-onnx

The source-separation runtime is from the k2-fsa sherpa-onnx project:

https://github.com/k2-fsa/sherpa-onnx

sherpa-onnx is distributed under the Apache License 2.0. The retained Windows
runtime and the Android ARM C API libraries are from the v1.13.4 release. The
Android build packages the upstream license under `assets/legal`.

## Spleeter

The two-stem source-separation model originates from Deezer's Spleeter project:

https://github.com/deezer/spleeter

Spleeter code is distributed under the MIT License. See the upstream repository
and model package for the full license, model information, and copyright
notices.

## Other runtime components

The minimal runtime also contains ONNX Runtime. Desktop media decoding uses
FFmpeg through imageio-ffmpeg; the Android APK instead uses Android MediaCodec
and does not bundle FFmpeg. The Android build packages the relevant upstream
runtime and model license texts under `assets/legal`.
