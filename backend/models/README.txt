Model files live here.

risk_model.pkl          tabular flood-risk model (included)
flood_image_model.pkl   YOUR CNN. Drop your own file here (any of: whole model saved with torch.save(model) or pickle,
                        a dict with state_dict + optional class_names / img_size / mean / std, a bare state_dict, TorchScript).
                        Missing keys such as class_names no longer crash the loader: defaults are classes ["Non_Flood","Flood"]
                        (index 1 = Flood), 224 px, ImageNet mean/std.
                        To override, create flood_image_config.json next to it, e.g.
                        {"class_names": ["Flood", "Non_Flood"], "img_size": 128}
                        Open http://localhost:8000/api/image-model to see how your file was understood.
flood_model.pkl         OPTIONAL CLIP model. If this file exists it is used instead of your CNN.

If your notebook defined its own network class, copy that class into backend/custom_model.py (see examples/custom_model.example.py).
Restart the backend after copying a new file.
