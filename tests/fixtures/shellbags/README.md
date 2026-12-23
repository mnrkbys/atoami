# ShellBags fixtures

`UsrClass.dat.xz`, `UsrClass.dat.LOG1.xz`, `UsrClass.dat.LOG2.xz` and `NTUSER_BAGMRU.DAT.xz` are the registry hives of
the same names from the test data of [regipy](https://github.com/mkorman90/regipy), commit `c272cb0`
(`regipy_tests/data/`), where they are already `xz` files and are included unchanged. The tests unpack them into a temporary directory.

`UsrClass.dat` is dirty: read alone it holds 29 ShellBags, and with the two logs applied it holds 38.
`NTUSER_BAGMRU.DAT` holds 102 under `Software\Microsoft\Windows\Shell\BagMRU`.

regipy is distributed under the MIT License, reproduced below.

```text
MIT License

Copyright (c) 2019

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
```
