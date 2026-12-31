The JPEG decoder from Blood's own `image` package at v0.0.23 (MIT, see LICENSE).
Other formats, encoders and resizing were removed. The decoding code is unchanged,
except that `jpeg_decode_with` reads the frame directly and `init_ac_positions`
moved here from the encoder.
