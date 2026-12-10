import 'package:flutter/material.dart';

class PendingNativeScreen extends StatelessWidget {
  const PendingNativeScreen({
    super.key,
    required this.title,
    required this.onBack,
  });
  final String title;
  final VoidCallback onBack;

  @override
  Widget build(BuildContext context) => ListView(
    padding: const EdgeInsets.all(20),
    children: [
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton.icon(
          onPressed: onBack,
          icon: const Icon(Icons.arrow_back),
          label: const Text('Volver al panel'),
        ),
      ),
      const SizedBox(height: 20),
      Text(
        title,
        style: const TextStyle(fontSize: 26, fontWeight: FontWeight.w800),
      ),
      const SizedBox(height: 16),
      const Text(
        'VISTA PREVIA · SIN CONEXIÓN',
        style: TextStyle(color: Color(0xFF896200), fontWeight: FontWeight.w800),
      ),
      const SizedBox(height: 12),
      const Card(
        child: Padding(
          padding: EdgeInsets.all(24),
          child: Text(
            'Adaptación nativa pendiente. Esta pantalla todavía no replica el módulo completo y no abre la web como sustituto. La aplicación actual continúa funcionando sin cambios.',
          ),
        ),
      ),
    ],
  );
}
