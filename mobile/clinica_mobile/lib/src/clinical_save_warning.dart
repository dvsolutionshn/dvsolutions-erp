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
      ClinicalFormResource.registrationLink => 'Enlaces de registro',
      ClinicalFormResource.product => 'Productos',
      ClinicalFormResource.stockOperation => 'Inventario',
      ClinicalFormResource.workspace => 'Gestión de la empresa',
      ClinicalFormResource.invoiceAction => 'Facturas y envíos',
      ClinicalFormResource.clinicalDelivery => 'Envíos clínicos',
      ClinicalFormResource.appointment ||
      ClinicalFormResource.appointmentAuxiliary ||
      ClinicalFormResource.appointmentAction => 'Citas',
      ClinicalFormResource.note => 'Expediente y notas',
      ClinicalFormResource.recipe => 'Recetas',
      ClinicalFormResource.document => 'Documentos clínicos',
      ClinicalFormResource.treatment => 'Tratamientos',
      ClinicalFormResource.plan => 'Planes de tratamiento',
      ClinicalFormResource.linkedControlSession ||
      ClinicalFormResource.linkedControlCreate => 'Citas y controles clínicos',
      ClinicalFormResource.controlSession ||
      ClinicalFormResource.controlCapacity => 'Controles clínicos',
    };
    final registration =
        warning.resource == ClinicalFormResource.registrationLink;
    final delivery = warning.resource == ClinicalFormResource.clinicalDelivery;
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
                registration
                    ? 'Un enlace de registro pudo haberse generado en ${company.name}, pero no se confirmó. No puede recuperarse desde este aviso; el enlace anterior podría seguir vigente.'
                    : delivery
                    ? 'Un envío clínico quedó sin confirmar en ${company.name}. Puede haberse realizado; revisá el canal antes de decidir otro envío manual. La app no lo repetirá automáticamente.'
                    : 'Un guardado quedó sin confirmar en ${company.name}. Revisá $section antes de crear otro registro.',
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
                          title: Text(
                            registration
                                ? 'Enlace sin confirmar'
                                : delivery
                                ? '¿Revisaste el envío?'
                                : '¿Revisaste el registro?',
                          ),
                          content: Text(
                            registration
                                ? 'El enlace anterior podría estar vigente aunque no se haya recuperado. Quitar este aviso no genera otro enlace. Si después generás otro, podrías tener varios enlaces vigentes.'
                                : delivery
                                ? 'Verificá el canal y el registro del proveedor. Quitar este aviso no confirma entrega ni vuelve a enviar; un intento desconocido no se repite desde la app.'
                                : 'Confirmá que verificaste si el guardado anterior existe antes de quitar este aviso. Este botón no guarda ni repite operaciones.',
                          ),
                          actions: [
                            TextButton(
                              onPressed: () => Navigator.pop(context, false),
                              child: const Text('Aún no'),
                            ),
                            FilledButton(
                              onPressed: () => Navigator.pop(context, true),
                              child: Text(
                                registration ? 'Entendido' : 'Sí, ya revisé',
                              ),
                            ),
                          ],
                        ),
                      );
                      if (confirmed == true &&
                          identical(session.saveWarning, warning)) {
                        session.acknowledgeSaveWarning();
                      }
                    },
                    child: Text(
                      registration ? 'Entiendo el estado' : 'Ya revisé',
                    ),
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
