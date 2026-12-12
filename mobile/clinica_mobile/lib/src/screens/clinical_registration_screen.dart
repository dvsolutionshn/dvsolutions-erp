import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_registration_state.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';

Future<void> showClinicalRegistrationLink(
  BuildContext context, {
  required ClinicalSessionController session,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  isDismissible: false,
  enableDrag: false,
  useSafeArea: true,
  builder: (_) => ClinicalRegistrationScreen(session: session),
);

class RegistrationOnlyPatients extends StatelessWidget {
  const RegistrationOnlyPatients({
    super.key,
    required this.session,
    required this.onBack,
    required this.onGenerate,
  });
  final ClinicalSessionController session;
  final VoidCallback onBack, onGenerate;
  @override
  Widget build(BuildContext context) => ListView(
    padding: const EdgeInsets.all(16),
    children: [
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton.icon(
          onPressed: onBack,
          icon: const Icon(Icons.arrow_back),
          label: const Text('Volver al panel'),
        ),
      ),
      const SizedBox(height: 16),
      ClinicCard(
        gradient: const LinearGradient(
          colors: [ClinicColors.navy, ClinicColors.navy2],
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              session.bootstrap!.company.name,
              style: const TextStyle(color: Colors.white70),
            ),
            const SizedBox(height: 8),
            const Text(
              'Registro de pacientes',
              style: TextStyle(
                color: Colors.white,
                fontSize: 26,
                fontWeight: FontWeight.w800,
              ),
            ),
            const SizedBox(height: 10),
            const Text(
              'Podés generar un enlace de registro con tus permisos actuales. Esta vista no consulta el directorio ni las fichas de pacientes.',
              style: TextStyle(color: Colors.white70, height: 1.5),
            ),
          ],
        ),
      ),
      const SizedBox(height: 16),
      OutlinedButton.icon(
        key: const Key('generate-registration-link'),
        onPressed: onGenerate,
        icon: const Icon(Icons.link),
        label: const Text('Generar y copiar enlace'),
      ),
    ],
  );
}

class ClinicalRegistrationScreen extends StatefulWidget {
  const ClinicalRegistrationScreen({
    super.key,
    required this.session,
    this.clipboard = const SystemRegistrationClipboard(),
  });
  final ClinicalSessionController session;
  final RegistrationClipboard clipboard;
  @override
  State<ClinicalRegistrationScreen> createState() =>
      _ClinicalRegistrationScreenState();
}

class _ClinicalRegistrationScreenState
    extends State<ClinicalRegistrationScreen> {
  late final ClinicalRegistrationController _state;
  bool _allowClose = false, _confirming = false;
  @override
  void initState() {
    super.initState();
    _state = ClinicalRegistrationController(
      widget.session,
      clipboard: widget.clipboard,
    );
    unawaited(_state.generateAndCopy());
  }

  Future<void> _close() async {
    if (_confirming || (_state.current && _state.busy)) return;
    if (_state.current && _state.ambiguous) {
      _confirming = true;
      final close = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('Enlace sin confirmar'),
          content: const Text(
            'El servidor podría haber generado el enlace. Al cerrar se descarta el intento que permite verificarlo. El enlace anterior podría seguir vigente; no se generará otro automáticamente.',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('Seguir verificando'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('Cerrar'),
            ),
          ],
        ),
      );
      _confirming = false;
      if (!mounted || close != true) return;
    }
    if (mounted) {
      setState(() => _allowClose = true);
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) Navigator.pop(context);
      });
    }
  }

  Future<void> _another() async {
    if (_confirming || !_state.current || _state.busy) return;
    _confirming = true;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('¿Generar otro enlace?'),
        content: const Text(
          'Se creará un enlace nuevo. El anterior podría seguir vigente hasta vencer y no se revoca desde este botón. Esta acción no envía mensajes ni registra una preconsulta.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Cancelar'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('Generar otro'),
          ),
        ],
      ),
    );
    _confirming = false;
    if (mounted && _state.current && confirmed == true) {
      await _state.generateAnother(confirmed: true);
    }
  }

  @override
  void dispose() {
    _state.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _state,
    builder: (context, _) {
      final current = _state.current, result = _state.result;
      return PopScope<void>(
        canPop: _allowClose || !current || (!_state.busy && !_state.ambiguous),
        onPopInvokedWithResult: (popped, _) {
          if (!popped) unawaited(_close());
        },
        child: FractionallySizedBox(
          heightFactor: .92,
          child: Scaffold(
            backgroundColor: ClinicColors.background,
            appBar: AppBar(
              automaticallyImplyLeading: false,
              title: const Text(
                'Enlace de registro',
                style: TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
              ),
              actions: [
                IconButton(
                  key: const Key('registration-close'),
                  tooltip: 'Cerrar enlace de registro',
                  onPressed: current && _state.busy ? null : _close,
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
            body: SafeArea(
              top: false,
              child: ListView(
                padding: const EdgeInsets.all(16),
                children: [
                  if (!current) ...[
                    const ClinicCard(
                      child: Text(
                        'El acceso cambió o la app pasó a segundo plano. El enlace y los datos locales se quitaron de esta pantalla. Si un guardado quedó sin confirmar, leé el aviso antes de generar otro.',
                      ),
                    ),
                    const SizedBox(height: 16),
                    FilledButton(
                      onPressed: _close,
                      child: const Text('Cerrar'),
                    ),
                  ] else ...[
                    ClinicCard(
                      gradient: const LinearGradient(
                        colors: [ClinicColors.navy, ClinicColors.navy2],
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            widget.session.bootstrap!.company.name,
                            style: const TextStyle(color: Colors.white70),
                          ),
                          const SizedBox(height: 8),
                          Text(
                            _state.definition?.title ??
                                'Registro de paciente nuevo',
                            style: const TextStyle(
                              color: Colors.white,
                              fontSize: 23,
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                          const SizedBox(height: 10),
                          Text(
                            _state.definition?.helpText ?? 'Generá un enlace de registro y copialo para entregarlo al paciente. No se envía ningún mensaje desde esta pantalla.',
                            style: const TextStyle(
                              color: Colors.white70,
                              height: 1.5,
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 16),
                    if (_state.loading || _state.saving || _state.copying)
                      ClinicCard(
                        child: Column(
                          children: [
                            const CircularProgressIndicator(),
                            const SizedBox(height: 12),
                            Text(
                              _state.copying
                                  ? 'Copiando enlace…'
                                  : 'Generando enlace…',
                            ),
                          ],
                        ),
                      ),
                    if (_state.failure != null) ...[
                      ClinicCard(
                        child: Text(
                          _state.failure!.message,
                          style: const TextStyle(
                            color: ClinicColors.danger,
                            height: 1.5,
                          ),
                        ),
                      ),
                      const SizedBox(height: 12),
                      if (!_state.busy &&
                          !_state.ambiguous &&
                          !_state.needsReload &&
                          result == null)
                        OutlinedButton(
                          onPressed: _state.generateAndCopy,
                          child: const Text('Volver a intentar'),
                        ),
                    ],
                    if (_state.ambiguous) ...[
                      const ClinicCard(
                        key: Key('registration-unknown'),
                        child: Text(
                          'No se pudo confirmar si el enlace fue generado. Podés verificar el mismo intento; no se generará otro ni se reenviará el guardado automáticamente.',
                        ),
                      ),
                      const SizedBox(height: 12),
                      if (!_state.needsReload)
                        FilledButton(
                          key: const Key('registration-verify'),
                          onPressed: _state.busy
                              ? null
                              : _state.verifySameIntent,
                          child: const Text('Verificar el mismo intento'),
                        ),
                    ],
                    if (result != null) ...[
                      Semantics(
                        liveRegion: true,
                        child: ClinicCard(
                          key: const Key('registration-result'),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Icon(
                                _state.copied
                                    ? Icons.check_circle_outline
                                    : Icons.link,
                                color: ClinicColors.navy2,
                                size: 34,
                              ),
                              const SizedBox(height: 10),
                              Text(
                                _state.copied
                                    ? 'Enlace copiado'
                                    : result.tokenAvailable
                                    ? 'Enlace generado'
                                    : 'Generación confirmada',
                                style: const TextStyle(
                                  fontSize: 21,
                                  fontWeight: FontWeight.w800,
                                ),
                              ),
                              const SizedBox(height: 10),
                              Text(
                                result.tokenAvailable
                                    ? '${widget.session.api.config.origin!.origin}/formularios/clinica/nuevo/…/'
                                    : 'El enlace ya se había generado, pero no puede recuperarse desde este intento por seguridad. No se creó otro enlace.',
                                style: const TextStyle(
                                  color: ClinicColors.muted,
                                  height: 1.5,
                                ),
                              ),
                              const SizedBox(height: 12),
                              Text(
                                'Vence: ${clinicShortDate(result.expiresAt.toLocal())} · ${clinicTime(result.expiresAt)} (hora del dispositivo).',
                              ),
                              if (result.tokenAvailable &&
                                  !_state.canCopy &&
                                  !_state.busy)
                                const Text(
                                  'Este enlace ya no está disponible para copiar. Podés generar otro con confirmación.',
                                ),
                            ],
                          ),
                        ),
                      ),
                      const SizedBox(height: 12),
                      if (result.tokenAvailable)
                        FilledButton.icon(
                          key: const Key('registration-copy'),
                          onPressed: _state.canCopy ? _state.copy : null,
                          icon: const Icon(Icons.copy_outlined),
                          label: Text(
                            _state.copied ? 'Copiar de nuevo' : 'Copiar enlace',
                          ),
                        ),
                    ],
                    if (!_state.busy &&
                        (result != null || _state.needsReload)) ...[
                      const SizedBox(height: 12),
                      OutlinedButton.icon(
                        key: const Key('registration-another'),
                        onPressed: _another,
                        icon: const Icon(Icons.add_link),
                        label: const Text('Generar otro enlace'),
                      ),
                    ],
                    const SizedBox(height: 16),
                    const Text(
                      'El enlace se conserva sólo mientras esta pantalla permanezca abierta y autorizada. Copiarlo lo coloca en el portapapeles del dispositivo, que puede conservarlo fuera de la app. No se borra el portapapeles ni se envía el enlace automáticamente.',
                      style: TextStyle(
                        color: ClinicColors.muted,
                        fontSize: 12,
                        height: 1.5,
                      ),
                    ),
                  ],
                ],
              ),
            ),
          ),
        ),
      );
    },
  );
}
