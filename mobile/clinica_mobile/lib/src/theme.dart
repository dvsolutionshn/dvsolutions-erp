import 'package:flutter/material.dart';

/// The clinical PWA palette, shared by the native preview's four companies.
abstract final class ClinicColors {
  static const navy = Color(0xFF12324A);
  static const navy2 = Color(0xFF185D68);
  static const teal = Color(0xFF22B8AD);
  static const pink = Color(0xFFE675A0);
  static const ink = Color(0xFF14283B);
  static const muted = Color(0xFF6E8191);
  static const line = Color(0xFFDBE6ED);
  static const background = Color(0xFFF2F7FA);
  static const blue = Color(0xFF2878D0);
  static const danger = Color(0xFFB94343);
}

ThemeData buildClinicTheme() {
  final scheme = ColorScheme.fromSeed(
    seedColor: ClinicColors.navy,
    primary: ClinicColors.navy,
    secondary: ClinicColors.teal,
    surface: Colors.white,
    error: ClinicColors.danger,
    onPrimary: Colors.white,
    onSecondary: ClinicColors.navy,
    onSurface: ClinicColors.ink,
  );
  final base = ThemeData(useMaterial3: true, colorScheme: scheme);
  return base.copyWith(
    scaffoldBackgroundColor: ClinicColors.background,
    textTheme: base.textTheme.apply(
      bodyColor: ClinicColors.ink,
      displayColor: ClinicColors.ink,
    ),
    appBarTheme: const AppBarThemeData(
      backgroundColor: ClinicColors.background,
      foregroundColor: ClinicColors.navy,
      elevation: 0,
      scrolledUnderElevation: 0,
    ),
    cardTheme: const CardThemeData(
      color: Colors.white,
      elevation: 0,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.all(Radius.circular(22)),
        side: BorderSide(color: ClinicColors.line, width: 1),
      ),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: Colors.white,
      contentPadding: const EdgeInsets.symmetric(horizontal: 15, vertical: 16),
      border: OutlineInputBorder(borderRadius: BorderRadius.circular(16)),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(16),
        borderSide: const BorderSide(color: Color(0xFFBFD0DB)),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(16),
        borderSide: const BorderSide(color: ClinicColors.teal, width: 2),
      ),
      labelStyle: const TextStyle(color: ClinicColors.muted),
      hintStyle: const TextStyle(color: ClinicColors.muted),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        minimumSize: const Size(48, 48),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(15)),
        textStyle: base.textTheme.labelLarge?.copyWith(
          fontWeight: FontWeight.w800,
        ),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        minimumSize: const Size(48, 48),
        side: const BorderSide(color: ClinicColors.line),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(15)),
      ),
    ),
    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(minimumSize: const Size(44, 44)),
    ),
    dividerTheme: const DividerThemeData(
      color: ClinicColors.line,
      thickness: 1,
      space: 1,
    ),
    bottomSheetTheme: const BottomSheetThemeData(
      backgroundColor: ClinicColors.background,
      modalBackgroundColor: ClinicColors.background,
      showDragHandle: true,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(28)),
      ),
    ),
    snackBarTheme: const SnackBarThemeData(
      behavior: SnackBarBehavior.floating,
      backgroundColor: ClinicColors.navy,
      contentTextStyle: TextStyle(color: Colors.white),
    ),
  );
}
