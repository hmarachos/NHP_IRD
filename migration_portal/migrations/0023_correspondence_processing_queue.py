from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("migration_portal", "0022_drive_file_references")]

    operations = [
        migrations.AddField(
            model_name="correspondence",
            name="processing_source_filename",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="correspondence",
            name="processing_token",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="correspondence",
            name="processing_lease_until",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddIndex(
            model_name="correspondence",
            index=models.Index(fields=["status", "processing_lease_until", "id"], name="corr_processing_queue_idx"),
        ),
    ]
