from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("migration_portal", "0025_remove_correspondence_relations")]

    operations = [
        migrations.CreateModel(
            name="CorrespondenceFolder",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("project", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="correspondence_folders", to="migration_portal.project")),
            ],
            options={"db_table": "correspondence_folders", "ordering": ["name", "id"]},
        ),
        migrations.AddConstraint(
            model_name="correspondencefolder",
            constraint=models.UniqueConstraint(fields=("project", "name"), name="corr_folder_project_name_uniq"),
        ),
        migrations.AddField(
            model_name="correspondence",
            name="folder",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="letters", to="migration_portal.correspondencefolder"),
        ),
    ]
