import 'package:flutter/material.dart';

import 'src/app.dart';

void main() {
  runApp(
    const ClinicNativeApp(
      previewEnabled: bool.fromEnvironment('CLINICA_PREVIEW'),
    ),
  );
}
