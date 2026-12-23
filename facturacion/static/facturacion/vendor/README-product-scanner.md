# Product barcode decoder (lazy, local asset)

`zxing-browser-0.2.1.min.js` is the unmodified UMD bundle from the official
`@zxing/browser` npm distribution, version **0.2.1**. It is loaded only after
the user presses the camera button in the four-clinic mobile product form.
There is no runtime CDN, image upload, or new stock/product saving endpoint.

Source repository: https://github.com/zxing-js/browser

Official tarball:
https://registry.npmjs.org/@zxing/browser/-/browser-0.2.1.tgz

Registry tarball integrity (SHA-512, verified before extraction):

`sha512-92pVfVDUXbc15xu9vIEmhNyqIEASMEkDF92CwT6T+7sg2EHXJRktH9CQKoQSXe51UtbNsj+Fm09H/JBWHMs/Sw==`

Unmodified `package/umd/zxing-browser.min.js` SHA-256:

`066bc34edfcdd4a33f0964aeec967752a0dea1ccaf36e58e319ac9fcb5070f6a`

Licenses retained alongside the bundle:

- `zxing-browser-LICENSE.txt`: MIT, from that exact package.
- `zxing-library-LICENSE.txt`: Apache-2.0, for the bundled ZXing library.
  The browser package declares peer `@zxing/library ^0.23.0`; the included
  Apache license is the original file from the official 0.23.0 tarball:
  https://registry.npmjs.org/@zxing/library/-/library-0.23.0.tgz
  (`sha512-6fkkoFwP8CHxl6ugnPsj74PLJgX2iRv5zczGAyt5OBzQgxFhuhF0NCEc4t4OvSr8xAv2MRLlI0Iu9ZGDZQ2urA==`).

No package tree, build command, or installation script was run to vendor these
files. The unminified upstream bundle and package metadata were inspected;
the UMD asset is self-contained. The library does not manage our camera:
the mobile controller owns tracks, a bounded canvas and scan scheduling.

Only EAN-13, EAN-8, UPC-A, UPC-E, Code 128, Code 39, ITF and Codabar are enabled.
Numeric-looking codes remain strings. UPC-A and EAN-13 beginning with zero have
identical bars: the decoder can normalize that ambiguous symbol to 12-digit
UPC-A. The mobile UI preserves an exact existing 12/13-digit value; otherwise it
stops the camera and asks the user to choose the printed 12-digit UPC-A or
13-digit EAN-13 explicitly. Neither variant is selected or saved automatically.
Editing the code, reopening/closing, submitting or backgrounding invalidates
pending choices. Browser/camera permission availability and optical performance
still need real-device testing.
