import 'package:flutter/material.dart';

import 'clinical_form_models.dart';
import 'clinical_state.dart';
import 'models.dart';
import 'theme.dart';

class ClinicalSaveWarningBanner extends StatelessWidget {
  const ClinicalSaveWarningBanner({
    super.key,
    required this.session,
    this.onReview,
  });
  final ClinicalSessionController session;
  final VoidCallback? onReview;
  @override
  Widget build(BuildContext context) {
    final warning = session.saveWarning;
    if (warning == null) return const SizedBox.shrink();
    final company = clinicCompanies.firstWhere(
      (item) => item.slug == warning.companySlug,
    );
    final section = switch (warning.resource) {
      ClinicalFormResource.patient => 'Pacientes',
      ClinicalFormResource.appointment ||
      ClinicalFormResource.appointmentAction => 'Citas',
      ClinicalFormResource.note => 'Expediente y notas',
      ClinicalFormResource.recipe => 'Recetas',
      ClinicalFormResource.document => 'Documentos clínicos',
      ClinicalFormResource.treatment => 'Tratamientos',
      ClinicalFormResource.plan => 'Planes de tratamiento',
      ClinicalFormResource.linkedControlSession => 'Citas y controles clínicos',
      ClinicalFormResource.controlSession ||
      ClinicalFormResource.controlCapacity => 'Controles clínicos',
    };
    return ConstrainedBox(
      constraints: const BoxConstraints(maxHeight: 210),
      child: SingleChildScrollView(
        child: Container(
          key: const Key('native-save-unconfirmed'),
          width: double.infinity,
          color: const Color(0xFFFFF2D7),
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                'Un guardado quedó sin confirmar en ${company.name}. Revisá $section antes de crear otro registro.',
                style: const TextStyle(
                  color: ClinicColors.navy,
                  fontSize: 12,
                  height: 1.4,
                ),
              ),
              Wrap(
                spacing: 12,
                children: [
                  if (onReview != null)
                    TextButton(
                      onPressed: onReview,
                      child: Text('Ver $section'),
                    ),
                  TextButton(
                    onPressed: () async {
                      final confirmed = await showDialog<bool>(
                        context: context,
                        builder: (context) => AlertDialog(
                          title: const Text('¿Revisaste el registro?'),
                          content: const Text(
                            'Confirmá que verificaste si el guardado anterior existe antes de quitar este aviso. Este botón no guarda ni repite operaciones.',
                          ),
                          actions: [
                            TextButton(
                              onPressed: () => Navigator.pop(context, false),
                              child: const Text('Aún no'),
                            ),
                            FilledButton(
                              onPressed: () => Navigator.pop(context, true),
                              child: const Text('Sí, ya revisé'),
                            ),
                          ],
                        ),
                      );
                      if (confirmed == true) session.acknowledgeSaveWarning();
                    },
                    child: const Text('Ya revisé'),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}
