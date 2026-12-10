import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../clinical_state.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';

/// An explicit native login, never a browser redirect or a preview fallback.
class ClinicalLoginScreen extends StatefulWidget {
  const ClinicalLoginScreen({super.key, required this.session, this.onPreview});

  final ClinicalSessionController session;
  final VoidCallback? onPreview;

  @override
  State<ClinicalLoginScreen> createState() => _ClinicalLoginScreenState();
}

class _ClinicalLoginScreenState extends State<ClinicalLoginScreen> {
  final _form = GlobalKey<FormState>();
  final _username = TextEditingController();
  final _password = TextEditingController();
  final _deviceCode = TextEditingController();
  final _deviceName = TextEditingController(text: 'App clínica nativa');
  bool _submitting = false;
  bool _authorizationExpanded = false;

  bool get _canInteract =>
      !_submitting && widget.session.phase == ClinicalSessionPhase.signedOut;

  Future<void> _submit() async {
    if (!_canInteract || !(_form.currentState?.validate() ?? false)) return;
    final username = _username.text.trim();
    // Password whitespace is meaningful. Never normalize, log or persist it.
    final password = _password.text;
    final code = _authorizationExpanded ? _deviceCode.text.trim() : '';
    final deviceName = _deviceName.text.trim();
    setState(() => _submitting = true);
    _password.clear();
    _deviceCode.clear();
    TextInput.finishAutofillContext(shouldSave: false);
    FocusScope.of(context).unfocus();
    try {
      await widget.session.login(
        username: username,
        password: password,
        deviceCode: code,
        deviceName: deviceName.isEmpty ? 'App clínica nativa' : deviceName,
      );
    } finally {
      TextInput.finishAutofillContext(shouldSave: false);
      if (mounted) setState(() => _submitting = false);
    }
  }

  void _selectCompany(String? slug) {
    if (!_canInteract ||
        slug == null ||
        slug == widget.session.selectedCompany) {
      return;
    }
    setState(() {
      widget.session.selectedCompany = slug;
      widget.session.failure = null;
      _password.clear();
      _deviceCode.clear();
    });
    TextInput.finishAutofillContext(shouldSave: false);
  }

  @override
  void dispose() {
    _password.clear();
    _deviceCode.clear();
    _username.dispose();
    _password.dispose();
    _deviceCode.dispose();
    _deviceName.dispose();
    TextInput.finishAutofillContext(shouldSave: false);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: widget.session,
    builder: (context, _) {
      final session = widget.session;
      final selected =
          clinicCompanies.any(
            (company) => company.slug == session.selectedCompany,
          )
          ? session.selectedCompany
          : null;
      final busy = _submitting || session.busy;
      return Scaffold(
        body: SafeArea(
          child: ListView(
            padding: const EdgeInsets.all(20),
            children: [
              Center(
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 520),
                  child: AutofillGroup(
                    onDisposeAction: AutofillContextAction.cancel,
                    child: Form(
                      key: _form,
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          ClinicCard(
                            gradient: const LinearGradient(
                              colors: [ClinicColors.navy, ClinicColors.navy2],
                            ),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                const Icon(
                                  Icons.health_and_safety_outlined,
                                  color: Colors.white,
                                  size: 38,
                                ),
                                const SizedBox(height: 16),
                                Text(
                                  'Acceso clínico',
                                  style: Theme.of(context)
                                      .textTheme
                                      .headlineMedium
                                      ?.copyWith(
                                        color: Colors.white,
                                        fontWeight: FontWeight.w800,
                                      ),
                                ),
                                const SizedBox(height: 10),
                                const Text(
                                  'Ingresá con tu usuario del sistema. La empresa y tus permisos se verifican en el servidor.',
                                  style: TextStyle(color: Colors.white),
                                ),
                              ],
                            ),
                          ),
                          const SizedBox(height: 24),
                          DropdownButtonFormField<String>(
                            key: ValueKey('login-company-$selected'),
                            initialValue: selected,
                            isExpanded: true,
                            itemHeight: null,
                            decoration: const InputDecoration(
                              labelText: 'Empresa',
                            ),
                            items: [
                              for (final company in clinicCompanies)
                                DropdownMenuItem(
                                  value: company.slug,
                                  child: Text(company.name, maxLines: 2),
                                ),
                            ],
                            onChanged: _canInteract ? _selectCompany : null,
                            validator: (value) => value == null
                                ? 'Seleccioná una empresa.'
                                : null,
                          ),
                          const SizedBox(height: 10),
                          const Text(
                            'Seleccionar una empresa no concede acceso a ella.',
                            style: TextStyle(color: ClinicColors.muted),
                          ),
                          const SizedBox(height: 20),
                          TextFormField(
                            key: const Key('login-username'),
                            controller: _username,
                            enabled: _canInteract,
                            maxLength: 254,
                            autofillHints: const [],
                            autocorrect: false,
                            enableSuggestions: false,
                            enableIMEPersonalizedLearning: false,
                            keyboardType: TextInputType.emailAddress,
                            textInputAction: TextInputAction.next,
                            decoration: const InputDecoration(
                              labelText: 'Usuario o correo',
                              counterText: '',
                            ),
                            validator: (value) =>
                                value == null || value.trim().isEmpty
                                ? 'Ingresá tu usuario o correo.'
                                : null,
                          ),
                          const SizedBox(height: 18),
                          TextFormField(
                            key: const Key('login-password'),
                            controller: _password,
                            enabled: _canInteract,
                            maxLength: 4096,
                            obscureText: true,
                            autofillHints: const [],
                            autocorrect: false,
                            enableSuggestions: false,
                            enableIMEPersonalizedLearning: false,
                            keyboardType: TextInputType.visiblePassword,
                            textInputAction: TextInputAction.done,
                            decoration: const InputDecoration(
                              labelText: 'Contraseña',
                              counterText: '',
                            ),
                            validator: (value) => value == null || value.isEmpty
                                ? 'Ingresá tu contraseña.'
                                : null,
                            onFieldSubmitted: _canInteract
                                ? (_) => _submit()
                                : null,
                          ),
                          const SizedBox(height: 12),
                          const Text(
                            'La contraseña no se guarda en la app.',
                            style: TextStyle(color: ClinicColors.muted),
                          ),
                          const SizedBox(height: 20),
                          ExpansionTile(
                            key: const Key('login-device-expansion'),
                            enabled: _canInteract,
                            tilePadding: EdgeInsets.zero,
                            title: const Text(
                              'Código de autorización opcional',
                            ),
                            onExpansionChanged: (expanded) {
                              setState(() {
                                _authorizationExpanded = expanded;
                                if (!expanded) _deviceCode.clear();
                              });
                            },
                            children: [
                              const Padding(
                                padding: EdgeInsets.only(bottom: 16),
                                child: Text(
                                  'Usá esta opción sólo si el administrador ya emitió un código para tu usuario y esta empresa. No crea usuarios ni cambia permisos.',
                                  style: TextStyle(color: ClinicColors.muted),
                                ),
                              ),
                              TextFormField(
                                key: const Key('login-device-code'),
                                controller: _deviceCode,
                                enabled: _canInteract,
                                obscureText: true,
                                maxLength: 256,
                                autofillHints: const [],
                                autocorrect: false,
                                enableSuggestions: false,
                                enableIMEPersonalizedLearning: false,
                                textInputAction: TextInputAction.next,
                                decoration: const InputDecoration(
                                  labelText: 'Código recibido',
                                  counterText: '',
                                ),
                              ),
                              const SizedBox(height: 18),
                              TextFormField(
                                key: const Key('login-device-name'),
                                controller: _deviceName,
                                enabled: _canInteract,
                                maxLength: 120,
                                autofillHints: const [],
                                autocorrect: false,
                                enableSuggestions: false,
                                enableIMEPersonalizedLearning: false,
                                decoration: const InputDecoration(
                                  labelText: 'Nombre de este dispositivo',
                                  counterText: '',
                                ),
                                validator: (value) =>
                                    _authorizationExpanded &&
                                        _deviceCode.text.trim().isNotEmpty &&
                                        (value == null || value.trim().isEmpty)
                                    ? 'Dale un nombre al dispositivo.'
                                    : null,
                              ),
                              const SizedBox(height: 16),
                            ],
                          ),
                          if (session.failure != null) ...[
                            const SizedBox(height: 16),
                            Semantics(
                              liveRegion: true,
                              child: ClinicCard(
                                key: const Key('login-failure'),
                                color: const Color(0xFFFFF4F2),
                                child: Text(session.failure!.message),
                              ),
                            ),
                          ],
                          if (busy) ...[
                            const SizedBox(height: 20),
                            const LinearProgressIndicator(
                              key: Key('login-progress'),
                            ),
                            const SizedBox(height: 12),
                            Semantics(
                              liveRegion: true,
                              child: Text(
                                session.phase ==
                                        ClinicalSessionPhase.bootstrapping
                                    ? 'Verificando empresa y permisos…'
                                    : 'Iniciando sesión segura…',
                              ),
                            ),
                          ],
                          const SizedBox(height: 24),
                          FilledButton(
                            key: const Key('login-submit'),
                            onPressed: _canInteract ? _submit : null,
                            child: const Text('Ingresar'),
                          ),
                          if (widget.onPreview != null) ...[
                            const SizedBox(height: 16),
                            TextButton(
                              key: const Key('login-preview'),
                              style: TextButton.styleFrom(
                                minimumSize: const Size(48, 48),
                              ),
                              onPressed: _canInteract ? widget.onPreview : null,
                              child: const Text(
                                'Ver vista previa con datos ficticios',
                                textAlign: TextAlign.center,
                              ),
                            ),
                          ],
                          const SizedBox(height: 16),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      );
    },
  );
}
