import 'package:flutter/material.dart';

import 'clinical_state.dart';
import 'models.dart';
import 'theme.dart';

class ClinicalAdministrativeReviewBanner extends StatelessWidget {
  const ClinicalAdministrativeReviewBanner({
    super.key,
    required this.session,
    this.onReview,
  });
  final ClinicalSessionController session;
  final VoidCallback? onReview;
  @override
  Widget build(BuildContext context) {
    final notice = session.administrativeReviewNotice;
    if (notice == null) return const SizedBox.shrink();
    final company = clinicCompanies.firstWhere(
      (value) => value.slug == notice.companySlug,
    );
    return ConstrainedBox(
      constraints: const BoxConstraints(maxHeight: 190),
      child: SingleChildScrollView(
        child: Container(
          key: const Key('native-administrative-review'),
          width: double.infinity,
          color: const Color(0xFFE8F3F5),
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                'Hay una compra guardada en ${company.name} que requiere revisión administrativa.',
                style: const TextStyle(
                  color: ClinicColors.navy,
                  fontSize: 12,
                  height: 1.4,
                ),
              ),
              Wrap(
                spacing: 10,
                children: [
                  if (onReview != null)
                    TextButton(
                      onPressed: onReview,
                      child: const Text('Consultar compras'),
                    ),
                  TextButton(
                    onPressed: () async {
                      final accepted = await showDialog<bool>(
                        context: context,
                        builder: (context) => AlertDialog(
                          title: const Text(
                            'Compra guardada; requiere revisión',
                          ),
                          content: const Text(
                            'El guardado está confirmado. No registres la compra otra vez. Revisá los documentos con tus permisos o solicitá revisión administrativa. Quitar este aviso no corrige el trámite pendiente.',
                          ),
                          actions: [
                            TextButton(
                              onPressed: () => Navigator.pop(context, false),
                              child: const Text('Mantener aviso'),
                            ),
                            FilledButton(
                              onPressed: () => Navigator.pop(context, true),
                              child: const Text('Entendido'),
                            ),
                          ],
                        ),
                      );
                      if (accepted == true) {
                        session.acknowledgeAdministrativeReview(notice);
                      }
                    },
                    child: const Text('Reconocer aviso'),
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
